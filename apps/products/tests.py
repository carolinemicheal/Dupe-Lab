from decimal import Decimal
from datetime import timedelta
from unittest.mock import patch
from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from .models import Product, PriceHistory, SimilarityCache
from .price_matching import extract_price, parse_offers, match_product, safe_offer_url
from .price_fetcher import get_price_snapshot, save_prices_to_history

class ListingMatchingTests(SimpleTestCase):
    def test_currency_strict(self):
        self.assertEqual(extract_price('₹1,299.50', 'in'), Decimal('1299.50'))
        self.assertEqual(extract_price('CA$20.00', 'ca'), Decimal('20.00'))
        self.assertEqual(extract_price('US$20.00', 'us'), Decimal('20.00'))
        for text in ('$299', 'USD 12', '₹300–₹500', '₹0', '₹1 ₹20', '₹-10'):
            self.assertIsNone(extract_price(text, 'in'))

    def test_brand_and_variant_match(self):
        name = 'Niacinamide 10% Zinc 1% 30ml'
        self.assertTrue(match_product('The Ordinary Niacinamide 10% Zinc 1% 30 ml', 'The Ordinary', name))
        self.assertFalse(match_product('Other Brand Niacinamide 10% Zinc 1% 30ml', 'The Ordinary', name))
        self.assertFalse(match_product('The Ordinary Niacinamide 10% Zinc 1% 60ml', 'The Ordinary', name))
        self.assertFalse(match_product('The Ordinary Niacinamide 10% Zinc 2% 30ml', 'The Ordinary', name))
        self.assertFalse(match_product('The Ordinary Niacinamide 10% Zinc 1% 30ml bundle', 'The Ordinary', name))

    def test_only_safe_links_and_matching_prices(self):
        good = {'title':'CeraVe Moisturizing Cream 100g', 'price':'₹599',
                'link':'https://www.nykaa.com/product/123', 'source':'Nykaa'}
        items = [good, good, {**good, 'price':'₹1', 'title':'Unrelated Moisturizing Cream'},
                 {**good, 'price':'$5'}, {**good, 'availability':'Out of stock'},
                 {**good, 'link':'https://nykaa.com.evil.test/fake'}]
        result = parse_offers(items, 'CeraVe', 'Moisturizing Cream', 'in')
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['price'], Decimal('599'))
        self.assertIsNone(result[0]['in_stock'])
        self.assertEqual(safe_offer_url('https://google.com/url?q=http://127.0.0.1'), '')
        self.assertEqual(safe_offer_url('http://nykaa.com/'), '')

    def test_google_shopping_routes_and_indian_retailers(self):
        url = 'https://www.google.com/search?ibp=oshop&prds=pid:123&q=cream'
        self.assertEqual(safe_offer_url(url),url)
        self.assertEqual(safe_offer_url('https://www.google.com/search?ibp=oshop&url=https://evil.example'), '')
        self.assertEqual(safe_offer_url('https://www.google.com/search?q=cream'), '')
        self.assertEqual(safe_offer_url('https://www.1mg.com/product/cerave'), 'https://www.1mg.com/product/cerave')

@override_settings(SERPER_API_KEY='test-api-key')
class PriceFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.product = Product.objects.create(brand='CeraVe', name='Moisturizing Cream', ingredients='water, glycerin', price=Decimal('16.99'), currency='USD')
        self.detail_url = reverse('products:detail', args=[self.product.slug])
        self.refresh_url = reverse('products:refresh_price', args=[self.product.pk])
        self.offer = {'retailer':'Nykaa', 'price':Decimal('599.00'), 'url':'https://www.nykaa.com/item/123', 'title':'CeraVe Moisturizing Cream 100g', 'in_stock':None}
    def test_refresh_and_separate_market_currency(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'shopping':[{
                'title': self.offer['title'], 'price':'₹599', 'link':self.offer['url'], 'source':'Nykaa'}]}
            response = self.client.post(self.refresh_url+'?market=in')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()['status'], 'updated')
            self.assertEqual(post.call_args.kwargs['json']['gl'], 'in')
            second = self.client.post(self.refresh_url+'?market=in')
            self.assertEqual(second.json()['status'], 'cached')
            self.assertEqual(post.call_count, 1)
        self.product.refresh_from_db()
        self.assertEqual(self.product.price, Decimal('16.99'))
        self.assertEqual(self.product.currency, 'USD')
        self.assertEqual(get_price_snapshot(self.product,'in')['offers'][0].currency, 'INR')
        self.assertFalse(get_price_snapshot(self.product,'ca')['offers'])
        api = self.client.get(reverse('products:api_prices',args=[self.product.pk])+'?market=in').json()
        self.assertEqual(api['offers'][0]['price'],'599.00')
        self.assertEqual(api['currency'],'INR')
        with patch('apps.products.price_fetcher.requests.post') as post:
            page = self.client.get(self.detail_url+'?market=in')
            self.assertContains(page,'INR 599.00')
            self.assertContains(page,'Availability unverified')
            self.assertContains(page,'USD 16.99')
            self.assertContains(page,'Lowest listed')
            post.assert_not_called()
    def test_latest_batch_only_and_old_data_ignored(self):
        PriceHistory.objects.create(product=self.product, price=1, retailer='Old', url=self.offer['url'], in_stock=True)
        save_prices_to_history(self.product,[{**self.offer, 'price':Decimal('300')}],'in')
        PriceHistory.objects.filter(batch_id__isnull=False).update(fetched_at=timezone.now()-timedelta(days=2))
        self.assertTrue(get_price_snapshot(self.product,'in')['stale'])
        save_prices_to_history(self.product,[self.offer],'in')
        current = get_price_snapshot(self.product,'in')
        self.assertEqual(len(current['offers']),1)
        self.assertEqual(current['offers'][0].price,Decimal('599'))
        self.assertFalse(current['stale'])
    def test_invalid_market_and_redirect(self):
        self.assertEqual(self.client.post(self.refresh_url+'?market=xx').status_code,400)
        self.assertEqual(self.client.get(self.refresh_url).status_code,405)
        self.assertEqual(self.client.get(reverse('products:resolve_url',args=[self.product.pk]),{'url':'https://evil.test/'}).status_code,400)
    @override_settings(SERPER_API_KEY='')
    def test_no_api_key(self):
        response = self.client.post(self.refresh_url)
        self.assertEqual(response.status_code,503)
        self.assertIn('SERPER_API_KEY',response.json()['message'])
    def test_exact_price_lookup_rejects_wrong_country_and_linkless(self):
        listing = {'title': self.offer['title'], 'price': '₹599',
                   'source': 'Nykaa', 'link': 'https://www.google.com/search?ibp=oshop&prds=pid:123&gl=us'}
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {
                'searchParameters': {'gl': 'in'},
                'shopping': [listing, {**listing, 'link': None}]}
            result = self.client.post(self.refresh_url+'?market=in').json()
            self.assertEqual(post.call_args.kwargs['json']['q'], 'CeraVe Moisturizing Cream India')
        self.assertEqual(result['status'], 'no_matches')
        self.assertIn('1 wrong-country listing', result['message'])
        self.assertEqual(PriceHistory.objects.count(), 0)

    def test_dupes_no_cross_currency(self):
        dupe = Product.objects.create(brand='Other',name='Cream',ingredients='water,glycerin',price=Decimal('10'),currency='INR')
        pair=SimilarityCache.objects.create(product_a=self.product,product_b=dupe,similarity_score=0.85)
        self.assertFalse(pair.is_budget_dupe)
        self.assertEqual(pair.dupe_score,85)
        dupe.currency='USD';dupe.save()
        self.assertTrue(pair.is_budget_dupe)
        self.assertAlmostEqual(pair.dupe_score,71.8,places=1)
    def test_catalog_and_dupe_template(self):
        p = Product.objects.create(brand='Brand B',name='Cream',ingredients='water,glycerin,petrolatum',price=Decimal('10.00'),currency='USD')
        SimilarityCache.objects.create(product_a=self.product,product_b=p,similarity_score=0.85)
        page = self.client.get(reverse('products:list')+'?currency=USD&sort=price_asc')
        self.assertContains(page,'USD 10.00')
        with patch('apps.recommendations.views.get_engine',side_effect=RuntimeError('use cache')):
            page = self.client.get(reverse('recommendations:dupe_finder',args=[self.product.slug]))
            self.assertContains(page,'85.0%')
            self.assertContains(page,'USD 6.99')
    def test_india_browse_keeps_usd_catalog_product(self):
        self.product.brand = 'Cetaphil'
        self.product.name = 'Gentle Skin Cleanser'
        self.product.save()
        for params in ['?q=cetaphil&currency=INR', '?q=cetaphil&market=in']:
            page = self.client.get(reverse('products:list') + params)
            self.assertEqual(page.context['total'], 1)
            self.assertContains(page,'Gentle Skin Cleanser')
            self.assertContains(page,'Local price not checked')
            self.assertContains(page,'Catalog: USD 16.99 (not live)')
            self.assertContains(page,'?market=in')

    def test_price_filter_and_sort_use_current_market_only(self):
        other = Product.objects.create(brand='Other', name='Lotion', ingredients='water', price=2, currency='USD')
        unknown = Product.objects.create(brand='Unknown', name='Lotion', ingredients='water', price=3, currency='USD')
        save_prices_to_history(self.product,[{**self.offer, 'price': Decimal('200')}],'in')
        PriceHistory.objects.filter(product=self.product).update(fetched_at=timezone.now()-timedelta(days=2))
        save_prices_to_history(self.product,[self.offer],'in')
        save_prices_to_history(other,[{**self.offer,'price':Decimal('400')}],'in')
        save_prices_to_history(other,[{**self.offer,'price':Decimal('99')}],'ca')
        page = self.client.get(reverse('products:list')+'?market=in&sort=price_asc')
        self.assertEqual([p.pk for p in page.context['products']],[other.pk,self.product.pk,unknown.pk])
        self.assertContains(page,'INR 599.00')
        self.assertContains(page,'INR 400.00')
        page = self.client.get(reverse('products:list')+'?market=in&min_price=350&max_price=500')
        self.assertEqual([p.pk for p in page.context['products']],[other.pk])
        page = self.client.get(reverse('products:list')+'?market=ca&max_price=100')
        self.assertEqual([p.pk for p in page.context['products']],[other.pk])
        PriceHistory.objects.filter(product=other,market='in').update(fetched_at=timezone.now()-timedelta(days=2))
        page = self.client.get(reverse('products:list')+'?market=in&max_price=500')
        self.assertEqual(page.context['total'],0)

    def test_no_match_diagnostic(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'shopping': [
                {'title':'CeraVe Moisturizing Cream 100g', 'price':'₹599', 'link':'https://unapproved.example/product'},
                {'title':'Other Brand Lotion','price':'₹99','link':'https://nykaa.com/item/123'},
            ]}
            result = self.client.post(self.refresh_url+'?market=in').json()
        self.assertEqual(result['status'],'no_matches')
        self.assertIn('1 product mismatch',result['message'])
        self.assertIn('1 unsupported link',result['message'])

    def test_catalog_import(self):
        call_command('load_products', verbosity=0)
        product=Product.objects.get(brand='CeraVe',name='Moisturizing Cream')
        self.assertEqual(product.currency,'USD')
        self.assertEqual(product.price,Decimal('16.99'))

@override_settings(SERPER_API_KEY='test-api-key', DISCOVERY_DAILY_LIMIT=2)
class DiscoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse('products:discover')
        self.listing = {'title': 'Foxtale Hydrating Face Wash 100 ml', 'price': '₹395',
                        'source': 'Foxtale', 'link': 'https://foxtale.in/products/the-daily-duet-cleanser'}

    def test_get_and_brand_shortcuts_do_not_consume_credits(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            page = self.client.get(self.url, {'q': 'Foxtale', 'market': 'in'})
            self.assertContains(page, 'Foxtale')
            self.assertContains(page, 'Beauty of Joseon')
            self.assertContains(page, 'Search retailers')
            post.assert_not_called()

    def test_discovery_no_catalog_mutation_and_cache(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'shopping': [
                self.listing, self.listing, {**self.listing, 'price': 'USD 3'},
                {**self.listing, 'title': 'Different brand lotion'},
                {**self.listing, 'link': 'https://foxtale.in.evil.example/fake'},
                {**self.listing, 'availability': 'Out of stock'},
            ]}
            response = self.client.post(self.url, {'q': 'Foxtale', 'market': 'in'})
            self.assertContains(response, 'INR 395.00')
            self.assertContains(response, 'No ingredient match calculated')
            self.assertEqual(len(response.context['result']['offers']), 1)
            self.assertEqual(post.call_args.kwargs['json']['gl'], 'in')
            self.assertEqual(Product.objects.count(), 0)
            self.assertEqual(PriceHistory.objects.count(), 0)
            self.client.post(self.url, {'q': 'foxtale', 'market': 'in'})
            self.assertEqual(post.call_count, 1)
            self.client.post(self.url, {'q': 'Foxtale', 'market': 'ca'})
            self.assertEqual(post.call_count, 2)
            limit = self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
            self.assertContains(limit, 'discovery limit')
            self.assertContains(limit, 'Open Google Shopping')
            self.assertEqual(post.call_count, 2)

    def test_confirmed_indian_market_preserves_retailers_and_linkless_discovery(self):
        link = 'https://www.google.com/search?ibp=oshop&prds=pid:123&gl=in&udm=28'
        listing = {'title': 'Minimalist 10% Niacinamide Face Serum', 'price': '₹236',
                   'source': 'Myntra', 'link': link}
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {
                'searchParameters': {'q': 'Minimalist skincare', 'gl': 'in', 'num': 40},
                'shopping': [listing, listing,
                             {**listing, 'source': 'Amazon.in', 'price': '₹949'},
                             {**listing, 'source': 'Minimalist', 'price': '₹569', 'link': None},
                             {**listing, 'link': link.replace('gl=in', 'gl=us')},
                             {**listing, 'price': '$5'}]}
            page = self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
            self.assertEqual(post.call_args.kwargs['json'], {
                'q': 'Minimalist skincare', 'gl': 'in', 'num': 40, 'page': 1})
        result = page.context['result']
        self.assertTrue(result['market_confirmed'])
        self.assertEqual(len(result['offers']), 3)
        self.assertEqual(result['diagnostics']['wrong_market'], 1)
        self.assertEqual(result['diagnostics']['wrong_price'], 1)
        self.assertEqual(sum(x['search_only'] for x in result['offers']), 1)
        self.assertContains(page, 'Search for this product')
        self.assertContains(page, 'No direct listing link supplied')
        self.assertEqual(PriceHistory.objects.count(), 0)

    def test_reject_provider_wrong_market_and_unconfirmed_linkless_results(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {
                'searchParameters': {'gl': 'us'}, 'shopping': [self.listing]}
            page = self.client.post(self.url, {'q': 'Foxtale', 'market': 'in'})
            self.assertContains(page, 'returned the wrong country')
            post.return_value.json.return_value = {
                'shopping': [{**self.listing, 'link': None}]}
            page = self.client.post(self.url, {'q': 'Foxtale', 'market': 'in'})
            self.assertEqual(page.context['result']['offers'], [])
            self.assertEqual(page.context['result']['diagnostics']['missing_link'], 1)

    def test_empty_search_has_fallback(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'shopping': []}
            response = self.client.post(self.url, {'q': 'Cetaphil', 'market': 'in'})
            self.assertContains(response, 'No usable shopping listings')
            self.assertContains(response, 'Open Google Shopping')

    def test_source_backed_catalog_and_indian_brand_filter(self):
        call_command('load_products', verbosity=0)
        self.assertEqual(Product.objects.count(), 68)
        self.assertEqual(Product.objects.exclude(ingredient_source_url='').count(), 35)
        product = Product.objects.get(brand='Minimalist', name='Hyaluronic Acid 2% Face Serum')
        self.assertIsNone(product.price)
        self.assertIsNone(product.rank)
        self.assertIn('1,2-Hexanediol', product.get_ingredient_list())
        self.assertTrue(product.made_in_india)
        page = self.client.get(reverse('products:detail', args=[product.slug]))
        self.assertContains(page, 'Brand-published ingredient list')
        self.assertContains(page, product.ingredient_source_url)
        self.assertContains(page, 'Broader retailer search')
        page = self.client.get(reverse('products:list'), {'indian_brands': '1'})
        self.assertEqual(page.context['total'], 29)
        page = self.client.get(reverse('products:list'), {'q': 'minimalist salicylic acid'})
        self.assertContains(page, 'Salicylic Acid 2% Face Serum')
        self.assertEqual(page.context['total'], 1)

    def test_catalog_pagination(self):
        for i in range(61):
            Product.objects.create(brand='Catalog Brand', name=f'Cream {i}', ingredients='water')
        page = self.client.get(reverse('products:list'), {'page': 2, 'q': 'Catalog Brand'})
        self.assertEqual(page.context['total'], 61)
        self.assertEqual(len(page.context['products']), 1)

    def test_apostrophe_brand_matching(self):
        self.assertTrue(match_product('Reequil Sunscreen SPF 50', "Re'equil", 'Sunscreen SPF 50'))

class CatalogValidationTests(TestCase):
    def test_catalog_validates_without_importing(self):
        call_command('validate_catalog', verbosity=0)
        self.assertEqual(Product.objects.count(), 0)

    def test_invalid_batch_rejected_without_import(self):
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from io import StringIO
        from django.core.management.base import CommandError
        with TemporaryDirectory() as tmp:
            csv_path = Path(tmp) / 'batch.csv'
            csv_path.write_text('brand,product_name,ingredients,product_category\nBrand,Name,Water,serum\nBrand,Name,Water,serum\n', encoding='utf-8')
            with self.assertRaises(CommandError):
                call_command('validate_catalog', csv=str(csv_path), require_source=True, stderr=StringIO())
        self.assertEqual(Product.objects.count(), 0)


@override_settings(SERPER_API_KEY='test-api-key', SERPER_DAILY_REQUEST_LIMIT=3,
                   PRICE_BATCH_DAILY_LIMIT=2, AUTO_PRICE_REFRESH_ENABLED=False)
class PriceBatchTests(TestCase):
    def setUp(self):
        cache.clear()
        self.products = [Product.objects.create(brand='TestBrand', name=f'Cream {i}',
                            ingredients='Water, Glycerin', category='moisturizer') for i in range(4)]

    def test_batch_rotates_and_daily_budget_shared_with_discovery(self):
        from .models import ShoppingRequestDay, PriceRefreshState
        from .price_fetcher import refresh_price_batch, search_shopping, PriceBudgetExceeded
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'searchParameters': {'gl': 'in'}, 'shopping': []}
            first = refresh_price_batch(limit=1)
            self.assertEqual(first['no_matches'], 1)
            cache.clear()  # simulate a process restart
            second = refresh_price_batch(limit=3)
            self.assertEqual(second['no_matches'], 1)
            self.assertIn('limit reached', second['error'])
            self.assertEqual(post.call_count, 2)
            attempted = set(PriceRefreshState.objects.filter(attempted_at__isnull=False).values_list('product_id', flat=True))
            self.assertEqual(attempted, {self.products[0].pk, self.products[1].pk})
            search_shopping('TestBrand skincare')
            with self.assertRaises(PriceBudgetExceeded):
                search_shopping('Another query')
            self.assertEqual(post.call_count, 3)
        day = ShoppingRequestDay.objects.get()
        self.assertEqual(day.requests, 3)
        self.assertEqual(day.batch_requests, 2)
        self.assertEqual(PriceHistory.objects.count(), 0)
        page = self.client.get(reverse('products:list'))
        self.assertContains(page, 'No reliable retailer match')

    def test_disabled_scheduled_command_never_calls_provider(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            call_command('refresh_prices', scheduled=True, verbosity=0)
            post.assert_not_called()

    @override_settings(SERPER_DAILY_REQUEST_LIMIT=20, PRICE_BATCH_DAILY_LIMIT=20)
    def test_admin_batch_limits_selected_products(self):
        from django.contrib.auth import get_user_model
        from .models import ShoppingRequestDay
        user = get_user_model().objects.create_superuser('owner', 'owner@example.com', 'test-password')
        self.client.force_login(user)
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'shopping': []}
            page = self.client.post(reverse('admin:products_product_changelist'), {
                'action': 'refresh_selected_india_prices',
                '_selected_action': [p.pk for p in self.products],
            }, follow=False)
            self.assertEqual(post.call_count, 3)
            self.assertEqual(ShoppingRequestDay.objects.get().batch_requests, 3)
            self.assertEqual(page.status_code, 302)

    def test_on_demand_cooldown_survives_cache_reset(self):
        from .price_fetcher import refresh_product_prices
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'shopping': []}
            self.assertEqual(refresh_product_prices(self.products[0])[1], 'no_matches')
            cache.clear()
            self.assertEqual(refresh_product_prices(self.products[0])[1], 'cooldown')
            self.assertEqual(post.call_count, 1)


class ComparablePricingTests(TestCase):
    def setUp(self):
        self.base = Product.objects.create(brand='Brand A', name='Cream', ingredients='Water, Glycerin',
                                          category='moisturizer', price=30, currency='USD')
        self.other = Product.objects.create(brand='Brand B', name='Cream', ingredients='Water, Glycerin',
                                           category='moisturizer', price=10, currency='USD')
        SimilarityCache.objects.create(product_a=self.base, product_b=self.other, similarity_score=.9)
        self.candidates = [{'product': self.other, 'similarity_score': .9}]

    def add_listing(self, product, amount, description, market='in', **extras):
        save_prices_to_history(product, [{
            'retailer': 'Nykaa', 'price': Decimal(amount),
            'url': 'https://www.nykaa.com/cream',
            'title': f'{product.brand} {product.name} {description}', 'in_stock': None,
            **extras,
        }], market)

    def test_normalized_savings_and_market_filter(self):
        from .live_comparison import live_budget_dupes
        self.add_listing(self.base, '600', '50ml')
        self.add_listing(self.other, '500', '100ml')
        rows = live_budget_dupes(self.base, self.candidates, 'in')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['base_per100'], Decimal('1200.00'))
        self.assertEqual(rows[0]['candidate_per100'], Decimal('500.00'))
        self.assertEqual(rows[0]['savings_per100'], Decimal('700.00'))
        self.assertEqual(rows[0]['savings_percent'], 58.3)
        self.assertFalse(live_budget_dupes(self.base, self.candidates, 'ca'))
        with patch('apps.recommendations.views.get_engine', side_effect=RuntimeError('use cache')):
            with patch('apps.products.price_fetcher.requests.post') as post:
                page = self.client.get(reverse('recommendations:dupe_finder', args=[self.base.slug]) + '?market=in')
                self.assertContains(page, 'Save INR 700.00 per 100 ml')
                api = self.client.get(reverse('recommendations:api_dupes'), {'product_id': self.base.pk, 'market': 'in'}).json()
                self.assertEqual(api['dupes'][0]['savings_per100'], '700.00')
                post.assert_not_called()
        page = self.client.get(reverse('products:detail', args=[self.base.slug]))
        self.assertContains(page, 'INR 1,200.00 / 100 ml')
        page = self.client.get(reverse('products:list'), {'market': 'in', 'priced_only': '1'})
        self.assertEqual(page.context['priced_count'], 2)
        PriceHistory.objects.filter(product=self.other).update(fetched_at=timezone.now()-timedelta(days=2))
        page = self.client.get(reverse('products:list'), {'market': 'in'})
        self.assertContains(page, 'Older listing (not current)')
        self.assertEqual(page.context['priced_count'], 1)
        page = self.client.get(reverse('products:list'), {'market': 'in', 'priced_only': '1'})
        self.assertEqual(page.context['total'], 1)

    def test_size_ambiguity_cross_unit_stale_and_wrong_variant(self):
        from .live_comparison import live_budget_dupes, package_measure
        self.assertIsNone(package_measure('Cream pack of 2 50ml'))
        self.assertIsNone(package_measure('Cream 2x50ml'))
        self.assertIsNone(package_measure('Cream 50ml x 2'))
        self.assertIsNone(package_measure('Cream travel size 50ml'))
        self.assertIsNone(package_measure('Cream 50ml 1.7 fl oz'))
        self.assertIsNone(package_measure('Cream 50g and 100g'))
        self.assertIsNone(package_measure('Cream'))
        self.add_listing(self.base, '600', '50ml')
        for size in ['100g', 'pack of 2 100ml', 'unknown size']:
            self.add_listing(self.other, '50', size)
            self.assertFalse(live_budget_dupes(self.base, self.candidates, 'in'))
        self.add_listing(self.other, '50', '100ml', title='Wrong Brand Cream 100ml')
        self.assertFalse(live_budget_dupes(self.base, self.candidates, 'in'))
        self.add_listing(self.other, '50', '100ml', in_stock=False)
        self.assertFalse(live_budget_dupes(self.base, self.candidates, 'in'))
        self.add_listing(self.other, '50', '100ml')
        PriceHistory.objects.filter(product=self.other).update(fetched_at=timezone.now()-timedelta(days=2))
        self.assertFalse(live_budget_dupes(self.base, self.candidates, 'in'))


@override_settings(SERPER_API_KEY='test-api-key', SERPER_DAILY_REQUEST_LIMIT=10, DISCOVERY_DAILY_LIMIT=10)
class DiscoveryPriceReuseTests(TestCase):
    def setUp(self):
        cache.clear()
        self.url = reverse('products:discover')
        self.product = Product.objects.create(brand='Minimalist', name='Vitamin C 10% Face Serum',
                        ingredients='Water, Glycerin', category='serum')
        self.variant = Product.objects.create(brand='Minimalist', name='Vitamin C 16% Face Serum',
                        ingredients='Water', category='serum')
        self.listing = {'title': 'Minimalist 10% Vitamin C Face Serum 30ml', 'price': '₹284',
                        'source': 'Purplle', 'link': 'https://www.google.com/search?ibp=oshop&prds=pid:123&gl=in'}

    def test_one_request_records_only_safe_unique_title_matches(self):
        from .models import ShoppingRequestDay
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {
                'searchParameters': {'gl': 'in'}, 'shopping': [
                    self.listing, self.listing,
                    {**self.listing, 'source': 'Nykaa', 'price': '₹300'},
                    {**self.listing, 'title': 'Minimalist 10% Vitamin C Face Serum with Retinol 30ml'},
                    {**self.listing, 'title': 'Minimalist 5% Vitamin C Face Serum 30ml'},
                    {**self.listing, 'title': 'Minimalist 10% Vitamin C Face Serum pack of 2 30ml'},
                    {**self.listing, 'link': None},
                    {**self.listing, 'link': 'https://www.google.com/search?tbm=shop&q=cream&gl=in'},
                    {**self.listing, 'link': self.listing['link'].replace('gl=in', 'gl=us')},
                    {**self.listing, 'availability': 'Out of stock'},
                ]}
            page = self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
            self.assertContains(page, '1 catalog product matched')
            self.assertContains(page, '2 listings recorded without extra shopping requests')
            self.assertContains(page, 'View catalog product')
            self.assertEqual(PriceHistory.objects.count(), 2)
            first_timestamp = PriceHistory.objects.first().fetched_at
            self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
            self.assertEqual(post.call_count, 1)
            self.assertEqual(PriceHistory.objects.count(), 2)
            self.assertEqual(PriceHistory.objects.first().fetched_at, first_timestamp)
        self.assertEqual(ShoppingRequestDay.objects.get().requests, 1)
        self.assertEqual(Product.objects.count(), 2)
        self.product.refresh_from_db()
        self.assertIsNone(self.product.price)
        snapshot = get_price_snapshot(self.product, 'in')
        self.assertEqual(snapshot['lookup_source'], 'discovery')
        self.assertEqual(snapshot['offers'][0].price, Decimal('284'))
        self.assertEqual(snapshot['checked_at'], first_timestamp)
        self.assertFalse(get_price_snapshot(self.variant, 'in')['offers'])
        catalog = self.client.get(reverse('products:list'), {'market': 'in', 'priced_only': '1'})
        self.assertContains(catalog, 'INR 284.00')
        self.assertContains(catalog, 'Discovery title match')

    def test_dedicated_search_wins_and_supplementary_discovery_is_visible(self):
        save_prices_to_history(self.product, [{
            'retailer': 'Minimalist', 'price': Decimal('499'), 'url': 'https://beminimalist.co/products/vitamin-c',
            'title': self.listing['title'], 'in_stock': None}], 'in')
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'searchParameters': {'gl': 'in'}, 'shopping': [self.listing]}
            self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
        current = get_price_snapshot(self.product, 'in')
        self.assertEqual(current['lookup_source'], 'product')
        self.assertEqual(current['offers'][0].price, Decimal('499'))
        catalog = self.client.get(reverse('products:list'), {'market': 'in', 'priced_only': '1'})
        self.assertContains(catalog, 'INR 499.00')
        detail = self.client.get(reverse('products:detail', args=[self.product.slug]))
        self.assertContains(detail, 'Other discovery listings')
        self.assertContains(detail, 'INR 284.00')
        from .live_comparison import current_listings
        self.assertEqual(current_listings([self.product], 'in')[self.product.pk][0].price, Decimal('499'))
        PriceHistory.objects.filter(lookup_source='product').update(fetched_at=timezone.now()-timedelta(days=2))
        self.assertEqual(get_price_snapshot(self.product, 'in')['lookup_source'], 'discovery')

    def test_unconfirmed_and_ambiguous_market_results_not_saved(self):
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'shopping': [self.listing]}
            self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
            self.assertEqual(PriceHistory.objects.count(), 0)
            Product.objects.create(brand='Minimalist', name='10% Vitamin C Face Serum',
                                   ingredients='Water', category='serum')
            cache.clear()
            post.return_value.json.return_value = {'searchParameters': {'gl': 'in'}, 'shopping': [self.listing]}
            self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
            self.assertEqual(PriceHistory.objects.count(), 0)

    def test_manual_dedicated_search_not_blocked_by_recent_discovery(self):
        from .price_fetcher import refresh_product_prices
        with patch('apps.products.price_fetcher.requests.post') as post:
            post.return_value.json.return_value = {'searchParameters': {'gl': 'in'}, 'shopping': [self.listing]}
            self.client.post(self.url, {'q': 'Minimalist', 'market': 'in'})
            snapshot, status = refresh_product_prices(self.product, 'in')
            self.assertEqual(status, 'updated')
            self.assertEqual(snapshot['lookup_source'], 'product')
            self.assertEqual(post.call_count, 2)

    def test_catalog_size_and_multi_strength_variant_matching(self):
        from .discovery_matching import matches_catalog_listing
        self.product.name = 'Niacinamide 10% Zinc 1% Serum 30ml'
        self.assertTrue(matches_catalog_listing('Minimalist Niacinamide 10% Zinc 1% Serum 30ml', self.product))
        self.assertFalse(matches_catalog_listing('Minimalist Niacinamide 1% Zinc 10% Serum 30ml', self.product))
        self.assertFalse(matches_catalog_listing('Minimalist Niacinamide 10% Zinc 1% Serum 60ml', self.product))
        self.assertFalse(matches_catalog_listing('Minimalist Niacinamide 10% Zinc 1% Serum', self.product))

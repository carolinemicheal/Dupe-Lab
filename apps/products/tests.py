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

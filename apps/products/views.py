import json
from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_http_methods
from django.core.paginator import Paginator
from django.db.models import Q, F, OuterRef, Subquery, Case, When, Value, IntegerField
from django.utils import timezone
from rest_framework.decorators import api_view
from rest_framework.response import Response
from apps.ingredients.safety import check_ingredient_safety
from .models import Product, SimilarityCache, PriceHistory, PriceRefreshState
from .serializers import ProductSerializer, ProductDetailSerializer
from .price_fetcher import get_price_snapshot, refresh_product_prices, PriceLookupError, PRICE_TTL
from .price_matching import MARKETS, safe_offer_url
from .discovery import INDIAN_BRANDS, GLOBAL_BRANDS, discover, shopping_fallback
from .live_comparison import listing_package


def home(request):
    featured = Product.objects.filter(rank__gte=4.0).order_by('-rank')[:8]
    categories = Product.objects.values_list('category', flat=True).distinct()
    total_products = Product.objects.count()
    return render(request, 'products/home.html', {
        'featured': featured,
        'categories': categories,
        'total_products': total_products,
    })


@require_GET
def resolve_price_url(request, product_id):
    """Legacy link only: redirect to a validated, previously saved listing."""
    from django.shortcuts import redirect
    product = get_object_or_404(Product, pk=product_id)
    url = safe_offer_url(request.GET.get('url', ''))
    if not url or not product.price_history.filter(url=url, batch_id__isnull=False).exists():
        return JsonResponse({'error': 'Unknown listing'}, status=400)
    return redirect(url)


def product_list(request):
    query        = request.GET.get('q', '').strip()
    category     = request.GET.get('category', '')
    skin_type    = request.GET.get('skin_type', '')
    min_price    = request.GET.get('min_price', '').strip()
    max_price    = request.GET.get('max_price', '').strip()
    made_in_india = request.GET.get('made_in_india', '')
    is_ayurvedic = request.GET.get('is_ayurvedic', '')
    indian_brands_only = request.GET.get('indian_brands', '')
    sort         = request.GET.get('sort', '')
    priced_only = request.GET.get('priced_only', '')
    # A shopping market controls retailer prices, not the catalog's reference currency.
    # Keep old currency-filter URLs working while changing their meaning to market.
    legacy_market = {'INR': 'in', 'USD': 'us', 'CAD': 'ca'}
    market = request.GET.get('market') or legacy_market.get(request.GET.get('currency','').upper(), 'in')
    if market not in MARKETS:
        market = 'in'
    currency = MARKETS[market]['currency']
    latest = PriceHistory.objects.filter(
        product_id=OuterRef('pk'), market=market, currency=currency,
        batch_id__isnull=False, fetched_at__gte=timezone.now()-PRICE_TTL,
    ).order_by('-lookup_source', '-fetched_at', '-pk')
    quotes = PriceHistory.objects.filter(
        product_id=OuterRef('pk'), batch_id=OuterRef('offer_batch'), market=market,
        currency=currency,
    ).exclude(in_stock=False).order_by('price', 'pk')

    last_attempt = PriceRefreshState.objects.filter(product_id=OuterRef('pk'), market=market)
    all_history = PriceHistory.objects.filter(product_id=OuterRef('pk'), market=market,
        currency=currency, batch_id__isnull=False).order_by('-fetched_at', '-pk')
    last_quotes = PriceHistory.objects.filter(
        product_id=OuterRef('pk'), batch_id=OuterRef('last_listing_batch'),
        market=market, currency=currency,
    ).exclude(in_stock=False).order_by('price', 'pk')
    products = Product.objects.annotate(
        last_listing_batch=Subquery(all_history.values('batch_id')[:1]),
        last_attempt_status=Subquery(last_attempt.values('status')[:1]),
        last_attempt_at=Subquery(last_attempt.values('attempted_at')[:1]),
        last_listing_at=Subquery(all_history.values('fetched_at')[:1]),
        offer_batch=Subquery(latest.values('batch_id')[:1]),
        market_checked_at=Subquery(latest.values('fetched_at')[:1]),
        market_listing_source=Subquery(latest.values('lookup_source')[:1]),
    ).annotate(market_price=Subquery(quotes.values('price')[:1]),
               market_retailer=Subquery(quotes.values('retailer')[:1]),
               last_listing_price=Subquery(last_quotes.values('price')[:1]),
               last_listing_retailer=Subquery(last_quotes.values('retailer')[:1]))

    if query:
        # Support combined brand + product searches (e.g. Cetaphil cleanser).
        for term in query.split()[:12]:
            products = products.filter(
                Q(name__icontains=term) | Q(brand__icontains=term) | Q(ingredients__icontains=term)
            )
    if category:
        products = products.filter(category=category)
    if skin_type in {'dry','oily','normal','combination','sensitive'}:
        products = products.filter(**{f'skin_{skin_type}': True})
    from decimal import Decimal, InvalidOperation
    for lookup, raw in [('market_price__gte', min_price), ('market_price__lte', max_price)]:
        if raw:
            try:
                value = Decimal(raw)
                if value.is_finite() and 0 <= value < Decimal('100000000'):
                    products = products.filter(**{lookup: value})
            except InvalidOperation:
                pass
    indian_brand_q = Q(brand__in=INDIAN_BRANDS)
    if indian_brands_only:
        products = products.filter(indian_brand_q)
    if made_in_india:
        products = products.filter(made_in_india=True)
    if is_ayurvedic:
        products = products.filter(is_ayurvedic=True)

    if priced_only:
        products = products.filter(market_price__isnull=False)

    if sort == 'price_asc':
        products = products.order_by(F('market_price').asc(nulls_last=True), 'brand', 'name')
    elif sort == 'price_desc':
        products = products.order_by(F('market_price').desc(nulls_last=True), 'brand', 'name')
    elif sort == 'rank':
        products = products.order_by(F('rank').desc(nulls_last=True), 'brand', 'name')
    elif market == 'in':
        products = products.annotate(india_first=Case(
            When(indian_brand_q, then=Value(0)), default=Value(1), output_field=IntegerField(),
        )).order_by('india_first', 'brand', 'name')

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        serializer = ProductSerializer(products[:20], many=True)
        return JsonResponse({'products': serializer.data, 'count': products.count()})

    priced_count = products.filter(market_price__isnull=False).count()
    page = Paginator(products, 60).get_page(request.GET.get('page'))
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'products/product_list.html', {
        'products': page.object_list,
        'page': page,
        'page_params': params.urlencode(),
        'query': query,
        'category': category,
        'skin_type': skin_type,
        'min_price': min_price,
        'market': market,
        'markets': MARKETS,
        'market_info': MARKETS[market],
        'max_price': max_price,
        'made_in_india': made_in_india,
        'indian_brands_only': indian_brands_only,
        'is_ayurvedic': is_ayurvedic,
        'sort': sort,
        'categories': Product.CATEGORY_CHOICES,
        'total': page.paginator.count,
        'priced_count': priced_count,
        'priced_only': priced_only,
    })


@require_http_methods(['GET', 'POST'])
def product_discovery(request):
    params = request.POST if request.method == 'POST' else request.GET
    query = ' '.join(params.get('q', '').split())[:100]
    market = params.get('market', 'in')
    if market not in MARKETS:
        market = 'in'
    result, error = None, None
    if request.method == 'POST':
        try:
            result = discover(query, market)
        except PriceLookupError as exc:
            error = str(exc)
    return render(request, 'products/discover.html', {
        'query': query, 'market': market, 'markets': MARKETS,
        'market_info': MARKETS[market], 'result': result, 'error': error,
        'indian_brands': INDIAN_BRANDS, 'global_brands': GLOBAL_BRANDS,
        'external_search': shopping_fallback(query, market) if query else '',
    })


def product_detail(request, slug):
    """Full product detail page with dupe recommendations and reviews."""
    product = get_object_or_404(Product, slug=slug)

    # ── Handle review submission ──────────────────────────────
    review_submitted = False
    review_error     = None

    if request.method == 'POST':
        from apps.reviews.models import ProductReview
        body   = request.POST.get('body', '').strip()
        author = request.POST.get('author', '').strip() or 'Anonymous'
        rating = request.POST.get('rating', '').strip()

        if len(body) < 10:
            review_error = 'Review must be at least 10 characters.'
        else:
            try:
                rating_val = int(rating) if rating else None
                if rating_val and not (1 <= rating_val <= 5):
                    rating_val = None
            except ValueError:
                rating_val = None

            ProductReview.objects.create(
                product=product,
                author=author,
                body=body,
                rating=rating_val,
                source='manual',
            )
            review_submitted = True

    # ── Price & ingredients ───────────────────────────────────
    market = request.GET.get('market', 'in')
    if market not in MARKETS:
        market = 'in'
    price_snapshot = get_price_snapshot(product, market)
    for offer in price_snapshot['offers']:
        offer.package = listing_package(offer)
    supplementary_discovery = None
    if price_snapshot['lookup_source'] == 'product':
        discovery_snapshot = get_price_snapshot(product, market, lookup_source='discovery')
        if discovery_snapshot['offers'] and not discovery_snapshot['stale']:
            known = {(o.retailer.casefold(), o.url, o.title.casefold(), o.price) for o in price_snapshot['offers']}
            discovery_snapshot['offers'] = [o for o in discovery_snapshot['offers']
                if (o.retailer.casefold(), o.url, o.title.casefold(), o.price) not in known]
            if discovery_snapshot['offers']:
                for offer in discovery_snapshot['offers']:
                    offer.package = listing_package(offer)
                supplementary_discovery = discovery_snapshot
    ingredients   = product.get_ingredient_list()

    # ── Similar products ──────────────────────────────────────
    similar_cache = (
        SimilarityCache.objects
        .filter(product_a=product, similarity_score__gte=0.3)
        .select_related('product_b')
        .order_by('-similarity_score')[:10]
    )

    budget_dupes = []
    for sc in similar_cache:
        if (sc.product_b.price
                and product.price
                and sc.is_budget_dupe):
            budget_dupes.append({
                'product': sc.product_b,
                'score':   sc.similarity_score,
                'saving':  round(product.price - sc.product_b.price, 0),
            })

    safety_flags = check_ingredient_safety(ingredients)

    # ── Reviews ───────────────────────────────────────────────
    from apps.reviews.models import ProductReview, ProductReviewAggregate

    reviews = (
        ProductReview.objects
        .filter(product=product)
        .order_by('-created_at')[:20]
    )

    try:
        review_aggregate = product.review_aggregate
    except ProductReviewAggregate.DoesNotExist:
        review_aggregate = None

    return render(request, 'products/product_detail.html', {
        'product':          product,
        'market': market,
        'markets': MARKETS,
        'market_info': MARKETS[market],
        'price_snapshot': price_snapshot,
        'supplementary_discovery': supplementary_discovery,
        'ingredients':      ingredients,
        'similar_products': similar_cache,
        'budget_dupes':     budget_dupes,
        'safety_flags':     safety_flags,
        'reviews':          reviews,
        'review_aggregate': review_aggregate,
        'review_submitted': review_submitted,
        'review_error':     review_error,
    })


@require_GET
def search_autocomplete(request):
    q = request.GET.get('q', '').strip()
    if len(q) < 2:
        return JsonResponse({'results': []})
    products = Product.objects.filter(
        Q(name__icontains=q) | Q(brand__icontains=q)
    ).values('id', 'name', 'brand', 'price', 'currency', 'slug')[:8]
    return JsonResponse({'results': list(products)})


@api_view(['GET'])
def api_search_product(request):
    q         = request.GET.get('q', '').strip()
    category  = request.GET.get('category', '')
    skin_type = request.GET.get('skin_type', '')
    products  = Product.objects.all()
    if q:
        products = products.filter(Q(name__icontains=q) | Q(brand__icontains=q))
    if category:
        products = products.filter(category=category)
    if skin_type in {'dry','oily','normal','combination','sensitive'}:
        products = products.filter(**{f'skin_{skin_type}': True})
    serializer = ProductSerializer(products[:20], many=True)
    return Response({'count': products.count(), 'results': serializer.data})


@api_view(['GET'])
def api_product_detail(request, pk):
    product    = get_object_or_404(Product, pk=pk)
    serializer = ProductDetailSerializer(product)
    return Response(serializer.data)


from django.views.decorators.http import require_POST

@require_POST
def refresh_price(request, product_id):
    product = get_object_or_404(Product, id=product_id)
    market = request.GET.get('market', 'in')
    if market not in MARKETS:
        return JsonResponse({'success': False, 'message': 'Unsupported market.'}, status=400)
    try:
        snapshot, status = refresh_product_prices(product, market)
    except PriceLookupError as exc:
        return JsonResponse({'success': False, 'message': str(exc)}, status=503)
    from django.core.cache import cache
    diagnostics = cache.get(f'price-diagnostics:{product.pk}:{market}', {})
    no_match_message = 'No reliable matching listings found. Existing results have not been replaced.'
    if diagnostics:
        if diagnostics.get('returned', 0):
            rejected = ', '.join(
                f"{diagnostics[key]} {label}" for key, label in [
                    ('wrong_market', 'wrong-country listing'), ('title_mismatch', 'product mismatch'), ('currency_or_price', 'wrong or missing price'),
                    ('unsupported_link', 'unsupported link'), ('out_of_stock', 'out of stock'),
                    ('malformed', 'malformed listing'),
                ] if diagnostics.get(key, 0)
            )
            no_match_message += f" Search returned {diagnostics['returned']} listings."
            if rejected:
                no_match_message += f" Rejected: {rejected}."
        else:
            no_match_message += ' The provider returned no shopping listings.'
    return JsonResponse({
        'success': status in {'updated', 'cached'},
        'status': status,
        'count': len(snapshot['offers']),
        'offers': [serialize_offer(offer) for offer in snapshot['offers']],
        'market': market,
        'currency': MARKETS[market]['currency'],
        'checked_at': snapshot['checked_at'],
        'lookup_source': snapshot['lookup_source'],
        'message': {
            'updated': 'Listings updated.',
            'cached': 'Showing recently checked listings.',
            'cooldown': 'Recently checked. Please wait before checking again.',
            'no_matches': no_match_message,
        }[status],
    })


def serialize_offer(offer):
    package = listing_package(offer)
    return {'retailer': offer.retailer, 'price': str(offer.price),
            'currency': offer.currency, 'title': offer.title, 'url': offer.url,
            'in_stock': offer.in_stock, 'lookup_source': offer.lookup_source,
            'package_size': str(package['amount']) if package else None,
            'package_unit': package['unit'] if package else None,
            'price_per_100': str(package['per100']) if package else None}

@require_GET
def api_product_prices(request, product_id):
    product = get_object_or_404(Product, pk=product_id)
    market = request.GET.get('market', 'in')
    if market not in MARKETS:
        return JsonResponse({'error': 'Unsupported market.'}, status=400)
    snapshot = get_price_snapshot(product, market)
    return JsonResponse({
        'product_id': product.pk, 'market': market, 'currency': MARKETS[market]['currency'],
        'checked_at': snapshot['checked_at'], 'stale': snapshot['stale'],
        'lookup_source': snapshot['lookup_source'],
        'offers': [serialize_offer(offer) for offer in snapshot['offers']],
    })

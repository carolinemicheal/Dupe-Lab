import json
from django.shortcuts import render, get_object_or_404
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.db.models import Q
from rest_framework.decorators import api_view
from rest_framework.response import Response
from apps.ingredients.safety import check_ingredient_safety
from .models import Product, SimilarityCache
from .serializers import ProductSerializer, ProductDetailSerializer
from .price_fetcher import get_price_snapshot, refresh_product_prices, PriceLookupError
from .price_matching import MARKETS, safe_offer_url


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
    sort         = request.GET.get('sort', '')
    catalog_currency = request.GET.get('currency', '').upper()
    if catalog_currency not in {'INR', 'USD', 'CAD'}:
        catalog_currency = ''
    if (min_price or max_price or sort in {'price_asc','price_desc'}) and not catalog_currency:
        catalog_currency = 'USD'

    products = Product.objects.all()

    if query:
        products = products.filter(
            Q(name__icontains=query) |
            Q(brand__icontains=query) |
            Q(ingredients__icontains=query)
        )
    if category:
        products = products.filter(category=category)
    if skin_type in {'dry','oily','normal','combination','sensitive'}:
        products = products.filter(**{f'skin_{skin_type}': True})
    if catalog_currency:
        products = products.filter(currency=catalog_currency)
    from decimal import Decimal, InvalidOperation
    for lookup, raw in [('price__gte', min_price), ('price__lte', max_price)]:
        if raw:
            try:
                value = Decimal(raw)
                if value.is_finite() and 0 <= value < Decimal('100000000'):
                    products = products.filter(**{lookup: value})
            except InvalidOperation:
                pass
    if made_in_india:
        products = products.filter(made_in_india=True)
    if is_ayurvedic:
        products = products.filter(is_ayurvedic=True)

    if sort == 'price_asc':
        products = products.filter(price__isnull=False).order_by('price')
    elif sort == 'price_desc':
        products = products.filter(price__isnull=False).order_by('-price')
    elif sort == 'rank':
        products = products.order_by('-rank')

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        serializer = ProductSerializer(products[:20], many=True)
        return JsonResponse({'products': serializer.data, 'count': products.count()})

    return render(request, 'products/product_list.html', {
        'products': products[:60],
        'query': query,
        'category': category,
        'skin_type': skin_type,
        'min_price': min_price,
        'catalog_currency': catalog_currency,
        'max_price': max_price,
        'made_in_india': made_in_india,
        'is_ayurvedic': is_ayurvedic,
        'sort': sort,
        'categories': Product.CATEGORY_CHOICES,
        'total': products.count(),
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
    return JsonResponse({
        'success': status in {'updated', 'cached'},
        'status': status,
        'count': len(snapshot['offers']),
        'offers': [serialize_offer(offer) for offer in snapshot['offers']],
        'market': market,
        'currency': MARKETS[market]['currency'],
        'checked_at': snapshot['checked_at'],
        'message': {
            'updated': 'Listings updated.',
            'cached': 'Showing recently checked listings.',
            'cooldown': 'Recently checked. Please wait before checking again.',
            'no_matches': 'No reliable matching listings found. Existing results have not been replaced.',
        }[status],
    })


def serialize_offer(offer):
    return {'retailer': offer.retailer, 'price': str(offer.price),
            'currency': offer.currency, 'title': offer.title, 'url': offer.url,
            'in_stock': offer.in_stock}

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
        'offers': [serialize_offer(offer) for offer in snapshot['offers']],
    })

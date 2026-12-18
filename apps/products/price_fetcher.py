"""Shopping price snapshots. Catalog prices and live listing prices stay separate."""
import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta, timezone as dt_timezone
from django.conf import settings
from django.core.cache import cache
from django.db import transaction, DatabaseError
from django.db.models import F, Q, OuterRef, Subquery
from django.utils import timezone
import requests
from .price_matching import MARKETS, parse_offers, safe_offer_url, listing_market_mismatch

logger = logging.getLogger(__name__)
SERPER_URL = "https://google.serper.dev/shopping"
PRICE_TTL = timedelta(hours=24)
REFRESH_COOLDOWN = 30 * 60

class PriceLookupError(Exception):
    pass

class PriceBudgetExceeded(PriceLookupError):
    pass


def reserve_shopping_request(batch=False):
    """Reserve before sending a request. Fail closed on DB or quota errors."""
    from .models import ShoppingRequestDay
    day = timezone.now().astimezone(dt_timezone.utc).date()
    try:
        ShoppingRequestDay.objects.get_or_create(day=day)
        rows = ShoppingRequestDay.objects.filter(
            day=day, requests__lt=max(0, settings.SERPER_DAILY_REQUEST_LIMIT))
        updates = {'requests': F('requests') + 1}
        if batch:
            rows = rows.filter(batch_requests__lt=max(0, settings.PRICE_BATCH_DAILY_LIMIT))
            updates['batch_requests'] = F('batch_requests') + 1
        reserved = rows.update(**updates)
    except DatabaseError:
        raise PriceLookupError('Unable to reserve a shopping request. No request was sent.')
    if not reserved:
        raise PriceBudgetExceeded('Daily shopping request limit reached. Try again tomorrow (UTC).')


@dataclass
class ShoppingResponse:
    items: list
    confirmed_market: bool


def search_shopping(query, market='in', *, batch=False):
    if market not in MARKETS:
        raise PriceLookupError('Unsupported market.')
    api_key = settings.SERPER_API_KEY
    if not api_key:
        raise PriceLookupError('Live lookup is not configured. Set SERPER_API_KEY.')
    reserve_shopping_request(batch=batch)
    try:
        response = requests.post(
            SERPER_URL,
            headers={'X-API-KEY': api_key, 'Content-Type': 'application/json'},
            # Reproduce the country and result count in the successful
            # Playground response; let the provider choose the language.
            json={'q': query, 'gl': market, 'num': 40, 'page': 1},
            timeout=12,
        )
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or not isinstance(data.get('shopping', []), list):
            raise ValueError('Unexpected shopping response')
    except (requests.RequestException, ValueError):
        logger.warning('Shopping lookup failed for market %s', market)
        raise PriceLookupError('Price service unavailable. Please retry later.')
    params = data.get('searchParameters') or {}
    echoed = params.get('gl') if isinstance(params, dict) else None
    if isinstance(echoed, str) and echoed.lower() != market:
        logger.warning('Shopping provider returned a different market (requested %s).', market)
        raise PriceLookupError('Shopping provider returned the wrong country. No foreign-currency prices were used.')
    items = data.get('shopping', [])
    logger.info('Shopping provider returned %s results; requested market=%s; market confirmed=%s',
                len(items), market, isinstance(echoed, str) and echoed.lower() == market)
    return ShoppingResponse(items, isinstance(echoed, str) and echoed.lower() == market)

def fetch_prices_for_product(product, market='in', *, batch=False):
    # A country name in the exact product query also helps distinguish
    # generic brand names and similarly named international SKUs.
    query = f'{product.brand} {product.name} {MARKETS[market]["name"]}'
    result = search_shopping(query, market, batch=batch)
    diagnostics = {}
    offers = parse_offers(result.items, product.brand, product.name, market, diagnostics)
    logger.warning('Shopping result counts product=%s market=%s: %s', product.pk, market, diagnostics)
    cache.set(f'price-diagnostics:{product.pk}:{market}', diagnostics, timeout=REFRESH_COOLDOWN)
    return offers

@transaction.atomic
def save_prices_to_history(product, price_results, market='in', *, lookup_source='product', retrieved_at=None):
    from .models import PriceHistory
    batch_id = uuid.uuid4()
    rows = PriceHistory.objects.bulk_create([
        PriceHistory(product=product, retailer=offer['retailer'], price=offer['price'],
                     url=offer['url'], title=offer['title'], in_stock=offer['in_stock'],
                     market=market, currency=MARKETS[market]['currency'], batch_id=batch_id, lookup_source=lookup_source)
        for offer in price_results
    ])
    # A discovered offer has the original provider response timestamp, not a
    # later viewing or saving timestamp. Direct lookups use the creation time.
    if retrieved_at is not None:
        PriceHistory.objects.filter(batch_id=batch_id).update(fetched_at=retrieved_at)
    return rows

def get_price_snapshot(product, market='in', *, lookup_source=None):
    """Prefer dedicated product checks among fresh batches; retain history."""
    qs = product.price_history.filter(market=market, batch_id__isnull=False,
                                      currency=MARKETS[market]['currency'])
    if lookup_source:
        qs = qs.filter(lookup_source=lookup_source)
    newer = qs.filter(fetched_at__gte=timezone.now() - PRICE_TTL)
    # "product" sorts above "discovery"; both values defined by model choices.
    latest = newer.order_by('-lookup_source', '-fetched_at', '-pk').first()
    if not latest:
        latest = qs.order_by('-fetched_at', '-pk').first()
    if not latest:
        return {'offers': [], 'checked_at': None, 'stale': True, 'lookup_source': None}
    offers = list(qs.filter(batch_id=latest.batch_id).order_by('price', 'retailer'))
    offers = [offer for offer in offers
              if safe_offer_url(offer.url) and not listing_market_mismatch(offer.url, market)
              and offer.currency == MARKETS[market]['currency'] and offer.in_stock is not False]
    return {'offers': offers, 'checked_at': latest.fetched_at,
            'stale': latest.fetched_at < timezone.now() - PRICE_TTL,
            'lookup_source': latest.lookup_source}


def refresh_product_prices(product, market='in', *, batch=False):
    from .models import PriceRefreshState
    if market not in MARKETS:
        raise PriceLookupError('Unsupported market.')
    if not settings.SERPER_API_KEY:
        raise PriceLookupError('Live lookup is not configured. Set SERPER_API_KEY.')
    snapshot = get_price_snapshot(product, market)
    now = timezone.now()
    interval = PRICE_TTL if batch else timedelta(seconds=REFRESH_COOLDOWN)
    if (snapshot['checked_at'] and snapshot['checked_at'] >= now - interval
            and (batch or snapshot['lookup_source'] == 'product')):
        return snapshot, 'cached'
    # Durable cooldown protects both successful and unsuccessful API lookups,
    # even after the web process restarts. A conditional update claims work.
    try:
        state, _ = PriceRefreshState.objects.get_or_create(product=product, market=market)
        claimed = PriceRefreshState.objects.filter(pk=state.pk).filter(
            Q(attempted_at__isnull=True) | Q(attempted_at__lt=now - interval)
        ).update(attempted_at=now, status='checking')
    except DatabaseError:
        raise PriceLookupError('Unable to reserve a product lookup. No request was sent.')
    if not claimed:
        return snapshot, 'cooldown'
    try:
        results = fetch_prices_for_product(product, market, batch=batch)
    except PriceBudgetExceeded:
        # No outbound request: don't penalize the product on tomorrow's run.
        PriceRefreshState.objects.filter(pk=state.pk, attempted_at=now).update(
            attempted_at=state.attempted_at, status=state.status)
        raise
    except PriceLookupError:
        PriceRefreshState.objects.filter(pk=state.pk, attempted_at=now).update(status='error')
        raise
    if not results:
        PriceRefreshState.objects.filter(pk=state.pk, attempted_at=now).update(status='no_matches')
        return snapshot, 'no_matches'
    save_prices_to_history(product, results, market)
    PriceRefreshState.objects.filter(pk=state.pk, attempted_at=now).update(status='updated')
    return get_price_snapshot(product, market), 'updated'


def refresh_price_batch(limit=5, market='in', queryset=None):
    """Opt-in batch only. One request per eligible product, oldest attempts first."""
    from .models import Product, PriceHistory, PriceRefreshState
    if market not in MARKETS:
        raise PriceLookupError('Unsupported market.')
    if not settings.SERPER_API_KEY:
        raise PriceLookupError('Live lookup is not configured. Set SERPER_API_KEY.')
    if not 1 <= limit <= 100:
        raise PriceLookupError('Batch limit must be between 1 and 100.')
    cutoff = timezone.now() - PRICE_TTL
    products = Product.objects.all() if queryset is None else queryset
    last_attempt = PriceRefreshState.objects.filter(
        product_id=OuterRef('pk'), market=market).values('attempted_at')[:1]
    fresh = PriceHistory.objects.filter(
        market=market, batch_id__isnull=False, fetched_at__gte=cutoff,
    ).values('product_id')
    eligible = products.exclude(pk__in=fresh).annotate(
        last_attempt=Subquery(last_attempt)
    ).filter(Q(last_attempt__isnull=True) | Q(last_attempt__lt=cutoff)).order_by(
        F('last_attempt').asc(nulls_first=True), 'pk'
    )
    stats = {'attempted': 0, 'updated': 0, 'no_matches': 0, 'skipped': 0, 'error': '', 'remaining': eligible.count()}
    for product in list(eligible[:limit]):
        try:
            _, status = refresh_product_prices(product, market, batch=True)
        except PriceBudgetExceeded as exc:
            stats['error'] = str(exc)
            break
        except PriceLookupError as exc:
            stats['error'] = str(exc)
            break  # Stop rather than burn requests on a failing provider.
        if status in {'updated', 'no_matches'}:
            stats['attempted'] += 1
            stats[status] += 1
        else:
            stats['skipped'] += 1
    stats['remaining'] = max(0, stats['remaining'] - stats['attempted'])
    return stats


def refresh_all_prices(limit=10, market='in'):
    """Compatibility wrapper for management command callers."""
    result = refresh_price_batch(limit=limit, market=market)
    if result['error']:
        raise PriceLookupError(result['error'])
    return result['updated']

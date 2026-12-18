"""Shopping price snapshots. Catalog prices and live listing prices stay separate."""
import logging
import uuid
from dataclasses import dataclass
from datetime import timedelta
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone
import requests
from .price_matching import MARKETS, parse_offers, safe_offer_url, listing_market_mismatch

logger = logging.getLogger(__name__)
SERPER_URL = "https://google.serper.dev/shopping"
PRICE_TTL = timedelta(hours=24)
REFRESH_COOLDOWN = 30 * 60

class PriceLookupError(Exception):
    pass

@dataclass
class ShoppingResponse:
    items: list
    confirmed_market: bool


def search_shopping(query, market='in'):
    if market not in MARKETS:
        raise PriceLookupError('Unsupported market.')
    api_key = settings.SERPER_API_KEY
    if not api_key:
        raise PriceLookupError('Live lookup is not configured. Set SERPER_API_KEY.')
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

def fetch_prices_for_product(product, market='in'):
    # A country name in the exact product query also helps distinguish
    # generic brand names and similarly named international SKUs.
    query = f'{product.brand} {product.name} {MARKETS[market]["name"]}'
    result = search_shopping(query, market)
    diagnostics = {}
    offers = parse_offers(result.items, product.brand, product.name, market, diagnostics)
    logger.warning('Shopping result counts product=%s market=%s: %s', product.pk, market, diagnostics)
    cache.set(f'price-diagnostics:{product.pk}:{market}', diagnostics, timeout=REFRESH_COOLDOWN)
    return offers

@transaction.atomic
def save_prices_to_history(product, price_results, market='in'):
    from .models import PriceHistory
    batch_id = uuid.uuid4()
    return PriceHistory.objects.bulk_create([
        PriceHistory(product=product, retailer=offer['retailer'], price=offer['price'],
                     url=offer['url'], title=offer['title'], in_stock=offer['in_stock'],
                     market=market, currency=MARKETS[market]['currency'], batch_id=batch_id)
        for offer in price_results
    ])

def get_price_snapshot(product, market='in'):
    """Most recent batch only, never a minimum over unrelated historical rows."""
    qs = product.price_history.filter(market=market, batch_id__isnull=False)
    latest = qs.order_by('-fetched_at', '-pk').first()
    if not latest:
        return {'offers': [], 'checked_at': None, 'stale': True}
    offers = list(qs.filter(batch_id=latest.batch_id).order_by('price', 'retailer'))
    offers = [offer for offer in offers
              if safe_offer_url(offer.url) and not listing_market_mismatch(offer.url, market) and offer.currency == MARKETS[market]['currency']
              and offer.in_stock is not False]
    return {'offers': offers, 'checked_at': latest.fetched_at,
            'stale': latest.fetched_at < timezone.now() - PRICE_TTL}

def refresh_product_prices(product, market='in'):
    snapshot = get_price_snapshot(product, market)
    if snapshot['checked_at'] and snapshot['checked_at'] >= timezone.now() - timedelta(seconds=REFRESH_COOLDOWN):
        return snapshot, 'cached'
    # Prevent repeated API-credit use even when no matching result is found.
    key = f'price-refresh:{product.pk}:{market}'
    if not cache.add(key, 1, timeout=REFRESH_COOLDOWN):
        return snapshot, 'cooldown'
    try:
        results = fetch_prices_for_product(product, market)
    except PriceLookupError:
        cache.delete(key)
        raise
    if not results:
        return snapshot, 'no_matches'
    save_prices_to_history(product, results, market)
    return get_price_snapshot(product, market), 'updated'

def refresh_all_prices(limit=100, market='in'):
    from .models import Product
    if market not in MARKETS:
        raise PriceLookupError('Unsupported market.')
    cutoff = timezone.now() - PRICE_TTL
    stale = Product.objects.exclude(
        pk__in=Product.objects.filter(price_history__market=market,
                                     price_history__batch_id__isnull=False,
                                     price_history__fetched_at__gte=cutoff)
    ).order_by('pk')[:limit]
    updated = 0
    for product in stale:
        _, status = refresh_product_prices(product, market)
        updated += status == 'updated'
    return updated

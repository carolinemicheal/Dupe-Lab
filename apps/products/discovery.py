"""Retailer discovery with conservative reuse of existing catalog title matches."""
import hashlib
import logging
from django.db import DatabaseError
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .price_fetcher import PriceLookupError, search_shopping
from .discovery_matching import reuse_discovery_offers
from .price_matching import (MARKETS, availability, extract_price, identify_retailer,
                             safe_offer_url, tokens, listing_market_mismatch)

INDIAN_BRANDS = (
    'Minimalist', 'Foxtale', "Re'equil", 'The Derma Co', 'Dot & Key', 'Plum',
    'Deconstruct', 'Dr. Sheth’s', 'Aqualogica', 'Fixderma', 'Conscious Chemist',
    'Earth Rhythm', 'Chemist at Play', 'Suganda', 'Pilgrim',
    'mCaffeine', 'Mamaearth', 'WOW Skin Science', 'Biotique', 'Himalaya',
    'Lotus Herbals', 'Lakmé', 'Forest Essentials', 'Kama Ayurveda', 'Khadi Natural',
    'Juicy Chemistry', 'Vilvah', 'St. Botanica', 'Ras Luxury Oils',
)
GLOBAL_BRANDS = (
    'Cetaphil', 'CeraVe', 'The Ordinary', 'Neutrogena', 'La Roche-Posay',
    'Avène', 'Bioderma', 'Vichy', 'Eucerin', 'Nivea', 'Garnier', "L’Oréal Paris",
    'Olay', 'Clinique', 'Kiehl’s', 'Paula’s Choice', 'COSRX',
    'Beauty of Joseon', 'Anua', 'Laneige', 'Isntree', 'SKIN1004',
    'iUNIK', 'Innisfree', 'Round Lab', 'Hada Labo', 'Shiseido', 'Simple',
    'The Inkey List', 'Drunk Elephant', 'Sebamed', 'POND’S',
)

def query_matches(title, query):
    """Search relevance only, not a claim of a formula or a specific variant."""
    wanted = tokens(query)
    found = tokens(title)
    # Joining punctuation/spacing handles Re'equil/Reequil and Dot & Key/DotKey.
    compact = lambda s: ''.join(c for c in s.casefold() if c.isalnum())
    return bool(wanted and wanted <= found) or (
        len(compact(query)) >= 4 and compact(query) in compact(title)
    )


def shopping_fallback(query, market):
    return 'https://www.google.com/search?' + urlencode({
        'q': query + ' skincare', 'tbm': 'shop', 'gl': market, 'hl': 'en',
    })


def discover(query, market):
    query = ' '.join(query.split())
    if not 2 <= len(query) <= 100 or not tokens(query):
        raise PriceLookupError('Enter a brand or product name (2–100 characters).')
    if market not in MARKETS:
        raise PriceLookupError('Unsupported shopping market.')
    digest = hashlib.sha256(query.casefold().encode()).hexdigest()
    key = f'discovery:v3:{market}:{digest}'
    previous = cache.get(key)
    if previous is not None:
        return previous
    if not settings.SERPER_API_KEY:
        raise PriceLookupError('Live lookup is not configured. Set SERPER_API_KEY.')
    lock = key + ':lock'
    if not cache.add(lock, True, timeout=30):
        raise PriceLookupError('This search is already running. Please try again shortly.')
    # The default Render service uses one worker. Shared cache is needed for a
    # coordinated quota if the service is scaled to multiple processes.
    budget_key = 'discovery:budget:' + timezone.now().date().isoformat()
    cache.add(budget_key, 0, timeout=48 * 60 * 60)
    try:
        if cache.incr(budget_key) > settings.DISCOVERY_DAILY_LIMIT:
            raise PriceLookupError('Today’s online discovery limit has been reached. Try the external shopping search below.')
        # The user-confirmed successful Playground query for a brand is
        # exactly "<brand> skincare" with gl=in. Keep that known-good request.
        response = search_shopping(query + ' skincare', market)
        items = response.items
        offers = {}
        counts = {'wrong_market': 0, 'irrelevant': 0, 'wrong_price': 0,
                  'unsupported_link': 0, 'missing_link': 0, 'out_of_stock': 0,
                  'malformed': 0}
        for item in items[:100]:
            if not isinstance(item, dict):
                counts['malformed'] += 1
                continue
            if listing_market_mismatch(item.get('link'), market):
                counts['wrong_market'] += 1
                continue
            title = item.get('title')
            if not isinstance(title, str) or not query_matches(title, query):
                counts['irrelevant'] += 1
                continue
            price = extract_price(item.get('price'), market)
            if price is None:
                counts['wrong_price'] += 1
                continue
            stock = availability(item)
            if stock is False:
                counts['out_of_stock'] += 1
                continue
            raw_url = item.get('link')
            url = safe_offer_url(raw_url)
            retailer = identify_retailer(item.get('source'), url)
            search_only = False
            if not url:
                if raw_url:
                    counts['unsupported_link'] += 1
                    continue
                # No direct listing link was supplied. When the provider
                # explicitly confirmed the market, show a plainly labelled
                # Google search link rather than inventing a retailer URL.
                if not response.confirmed_market or not item.get('source'):
                    counts['missing_link'] += 1
                    continue
                url = shopping_fallback(title[:200] + ' ' + retailer, market)
                search_only = True
            offer = {
                'title': title[:500], 'url': url, 'price': price,
                'retailer': retailer, 'in_stock': stock, 'search_only': search_only,
            }
            # A single Google product link is often shared by multiple
            # retailers and offers; do not collapse those into a single price.
            offers[(retailer.casefold(), url, title.casefold(), price)] = offer
        result = {
            'offers': sorted(offers.values(), key=lambda x: (x['price'], x['title'])),
            'returned': len(items), 'checked_at': timezone.now(), 'diagnostics': counts,
            'market_confirmed': response.confirmed_market,
        }
        # This runs once per successful uncached, user-initiated response. A
        # cache hit must never create new rows or make old prices appear newer.
        try:
            result['catalog_matches'] = reuse_discovery_offers(
                result['offers'], market, result['checked_at'],
                market_confirmed=response.confirmed_market)
        except DatabaseError:
            logging.getLogger(__name__).exception('Discovery price reuse failed')
            for offer in result['offers']:
                offer.pop('catalog_slug', None)
                offer.pop('catalog_name', None)
            result['catalog_matches'] = {'error': True, 'products_matched': 0, 'offers_saved': 0}
        cache.set(key, result, timeout=6 * 60 * 60)
        return result
    finally:
        cache.delete(lock)

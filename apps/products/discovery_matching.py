"""Reuse high-confidence title matches from one explicit discovery response.

A discovery price is an observation, not an ingredient verification or a new
catalog product. Never spend credits, infer missing links, or refresh a cached
response's timestamp.
"""
from collections import defaultdict
from decimal import Decimal
import re
from urllib.parse import urlsplit, parse_qs

from django.db import transaction

from .models import Product
from .price_fetcher import save_prices_to_history
from .price_matching import PACK, SIZE, STRENGTH, sizes, strengths, tokens, safe_offer_url, listing_market_mismatch


def identity_signature(text):
    return frozenset(tokens(SIZE.sub(' ', text)))


def matches_catalog_listing(title, product):
    expected = f'{product.brand} {product.name}'
    if PACK.search(title) or PACK.search(expected):
        return False
    if not identity_signature(expected) or identity_signature(title) != identity_signature(expected):
        return False
    if strengths(title) != strengths(expected) or len(STRENGTH.findall(title)) != len(STRENGTH.findall(expected)):
        return False
    expected_sizes = sizes(expected)
    actual_sizes = sizes(title)
    if expected_sizes and actual_sizes != expected_sizes:
        return False
    if len(SIZE.findall(title)) > 1:
        return False
    # Never match a multi-strength title by merely comparing sets. This could
    # silently swap 10% niacinamide + 1% zinc to 1% niacinamide + 10% zinc.
    if len(STRENGTH.findall(expected)) > 1:
        ordered = lambda x: re.findall(r'[a-z0-9]+', SIZE.sub(' ', x).casefold())
        if ordered(title) != ordered(expected):
            return False
    return True


def specific_listing_link(value):
    if not safe_offer_url(value):
        return False
    parsed = urlsplit(value)
    host = (parsed.hostname or '').lower()
    if host in {'google.com', 'www.google.com', 'google.co.in', 'www.google.co.in', 'google.ca', 'www.google.ca'}:
        return bool(re.match(r'^/shopping/product/[^/]+', parsed.path)
                    or (parsed.path == '/search' and parse_qs(parsed.query, max_num_fields=100).get('prds')))
    # Generic retailer landing/search/collection pages do not identify an offer.
    path = parsed.path.strip('/').casefold()
    return bool(path and path.split('/')[0] not in {'search', 'collections', 'category', 'categories'})


@transaction.atomic
def reuse_discovery_offers(offers, market, checked_at, *, market_confirmed):
    if not market_confirmed:
        return {'products_matched': 0, 'offers_saved': 0, 'market_unconfirmed': True}
    # Match by exact normalized title, without requiring word order for a
    # single-strength listing (e.g. "Vitamin C 10%" vs "10% Vitamin C").
    index = defaultdict(list)
    for product in Product.objects.only('pk', 'brand', 'name', 'slug'):
        index[identity_signature(f'{product.brand} {product.name}')].append(product)
    grouped = {}
    for offer in offers:
        if offer.get('search_only') or offer.get('in_stock') is False:
            continue
        if (not specific_listing_link(offer.get('url')) or listing_market_mismatch(offer['url'], market)
                or not isinstance(offer.get('price'), Decimal) or offer['price'] <= 0):
            continue
        matches = [p for p in index.get(identity_signature(offer['title']), [])
                   if matches_catalog_listing(offer['title'], p)]
        if len(matches) != 1:
            continue
        product = matches[0]
        if product.pk not in grouped:
            grouped[product.pk] = (product, [])
        grouped[product.pk][1].append(offer)

    saved = 0
    for product, listings in grouped.values():
        rows = save_prices_to_history(product, listings, market, lookup_source='discovery', retrieved_at=checked_at)
        saved += len(rows)
        for offer in listings:
            offer['catalog_slug'] = product.slug
            offer['catalog_name'] = product.name

    return {'products_matched': len(grouped), 'offers_saved': saved, 'market_unconfirmed': False}

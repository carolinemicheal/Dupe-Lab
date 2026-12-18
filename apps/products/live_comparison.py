"""Conservative comparison of recent matched listing prices, with explicit units."""
from decimal import Decimal, ROUND_HALF_UP

from django.conf import settings
from django.db.models import OuterRef, Subquery
from django.utils import timezone

from .models import PriceHistory
from .price_fetcher import PRICE_TTL
from .price_matching import MARKETS, PACK, SIZE, sizes, match_product, safe_offer_url, listing_market_mismatch

CENT = Decimal('0.01')


def package_measure(title):
    """Only an unambiguous single g or ml package. No mass/volume conversion."""
    if not title or PACK.search(title):
        return None
    if len(SIZE.findall(title)) != 1:
        return None
    measurements = sizes(title)
    if len(measurements) != 1:
        return None
    amount, unit = next(iter(measurements))
    if unit not in {'g', 'ml'} or amount <= 0 or amount > 10000:
        return None
    return amount, unit


def current_listings(products, market):
    """One bulk read of the newest recent batch per product; no API requests."""
    if market not in MARKETS:
        return {}
    by_id = {p.pk: p for p in products}
    if not by_id:
        return {}
    cutoff = timezone.now() - PRICE_TTL
    currency = MARKETS[market]['currency']
    latest = PriceHistory.objects.filter(product_id=OuterRef('product_id'),
        market=market, currency=currency, batch_id__isnull=False,
        fetched_at__gte=cutoff).order_by('-lookup_source', '-fetched_at', '-pk')
    rows = PriceHistory.objects.filter(product_id__in=by_id, market=market,
        currency=currency, batch_id=Subquery(latest.values('batch_id')[:1]),
        fetched_at__gte=cutoff, price__gt=0).exclude(in_stock=False).order_by('price', 'pk')
    result = {}
    for row in rows:
        product = by_id[row.product_id]
        if (not safe_offer_url(row.url) or listing_market_mismatch(row.url, market)
                or not match_product(row.title, product.brand, product.name)):
            continue
        result.setdefault(row.product_id, []).append(row)
    return result


def listing_package(offer):
    measured = package_measure(offer.title)
    if not measured:
        return None
    amount, unit = measured
    return {'amount': amount, 'unit': unit,
            'per100': (offer.price * 100 / amount).quantize(CENT, rounding=ROUND_HALF_UP)}


def best_by_unit(offers):
    choices = {}
    for offer in offers:
        measured = package_measure(offer.title)
        if not measured:
            continue
        amount, unit = measured
        per100 = offer.price * 100 / amount
        if unit not in choices or per100 < choices[unit]['per100']:
            choices[unit] = {'offer': offer, 'amount': amount, 'unit': unit, 'per100': per100}
    return choices


def live_budget_dupes(product, candidates, market, listings=None):
    """Rank formula-similar, same-category options by savings per 100 g/ml."""
    if listings is None:
        listings = current_listings([product, *[r['product'] for r in candidates]], market)
    base_units = best_by_unit(listings.get(product.pk, []))
    results = []
    for r in candidates:
        other = r['product']
        similarity = r['similarity_score']
        if other.category != product.category or similarity < getattr(settings, 'BUDGET_DUPE_SIMILARITY_THRESHOLD', 0.75):
            continue
        for unit, choice in best_by_unit(listings.get(other.pk, [])).items():
            base = base_units.get(unit)
            if not base or choice['per100'] >= base['per100']:
                continue
            savings = base['per100'] - choice['per100']
            ratio = savings / base['per100']
            rounded = savings.quantize(CENT, rounding=ROUND_HALF_UP)
            if rounded <= 0:
                continue
            results.append({
                'product': other, 'similarity_score': similarity,
                'currency': base['offer'].currency, 'unit': unit,
                'base_price': base['offer'].price, 'base_size': base['amount'],
                'base_retailer': base['offer'].retailer, 'base_url': base['offer'].url,
                'candidate_price': choice['offer'].price, 'candidate_size': choice['amount'],
                'candidate_retailer': choice['offer'].retailer, 'candidate_url': choice['offer'].url,
                'base_per100': base['per100'].quantize(CENT, rounding=ROUND_HALF_UP),
                'candidate_per100': choice['per100'].quantize(CENT, rounding=ROUND_HALF_UP),
                'savings_per100': rounded,
                'savings_percent': round(float(ratio) * 100, 1),
                'live_dupe_score': round((0.7 * similarity + 0.3 * float(ratio)) * 100, 1),
            })
    return sorted(results, key=lambda r: (-r['live_dupe_score'], -r['similarity_score'], r['product'].pk))

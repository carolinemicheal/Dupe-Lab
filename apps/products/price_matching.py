"""Pure helpers for conservative, country-specific shopping result matching."""
import re
import unicodedata
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit, parse_qs

MARKETS = {
    'in': {'name': 'India', 'currency': 'INR', 'symbol': '₹'},
    'ca': {'name': 'Canada', 'currency': 'CAD', 'symbol': 'CA$'},
    'us': {'name': 'United States', 'currency': 'USD', 'symbol': 'US$'},
}
RETAILERS = {
    'nykaa.com': 'Nykaa', 'amazon.in': 'Amazon India', 'tira.com': 'Tira',
    'tirabeauty.com': 'Tira', 'purplle.com': 'Purplle', 'myntra.com': 'Myntra',
    'flipkart.com': 'Flipkart', 'sephora.in': 'Sephora India',
    'shoppersstop.com': 'Shoppers Stop', 'tatacliq.com': 'Tata CLiQ',
    'amazon.ca': 'Amazon Canada', 'shoppersdrugmart.ca': 'Shoppers Drug Mart',
    'amazon.com': 'Amazon US', 'sephora.com': 'Sephora',
    'ulta.com': 'Ulta', 'walmart.com': 'Walmart US', 'walmart.ca': 'Walmart Canada',
    'target.com': 'Target', 'theordinary.com': 'The Ordinary',
    '1mg.com': 'Tata 1mg', 'netmeds.com': 'Netmeds', 'pharmeasy.in': 'PharmEasy',
    'apollopharmacy.in': 'Apollo Pharmacy', 'firstcry.com': 'FirstCry',
    'healthandglow.com': 'Health & Glow', 'cetaphil.in': 'Cetaphil India',
    'beminimalist.co': 'Minimalist', 'foxtale.in': 'Foxtale',
    'reequil.com': "Re'equil", 'thedermaco.com': 'The Derma Co',
    'dotandkey.com': 'Dot & Key', 'plumgoodness.com': 'Plum',
    'deconstruct.in': 'Deconstruct', 'drsheths.com': "Dr. Sheth's",
    'aqualogica.in': 'Aqualogica', 'fixderma.com': 'Fixderma',
    'consciouschemist.com': 'Conscious Chemist', 'discoverpilgrim.com': 'Pilgrim',
    'mamaearth.in': 'Mamaearth', 'mcaffeine.com': 'mCaffeine',
    'himalayawellness.in': 'Himalaya', 'biotique.com': 'Biotique',
    'cosrx.com': 'COSRX', 'ceraveindia.com': 'CeraVe India',
    'beautyofjoseon.com': 'Beauty of Joseon',
    'forestessentialsindia.com': 'Forest Essentials', 'kamaayurveda.in': 'Kama Ayurveda',
    'bigbasket.com': 'BigBasket', 'blinkit.com': 'Blinkit', 'zepto.com': 'Zepto',
    'jiomart.com': 'JioMart', 'medplusmart.com': 'MedPlus Mart',
}
STOP = {'and', 'the', 'for', 'with', 'of', 'in', 'a', 'an', 'by'}
PACK = re.compile(
    r'\b(?:bundle|gift set|value set|combo|(?:pack|set)\s+of|\d+[\s-]*pack|multipack|sample|tester|refill|duo|trio|mini|travel size)\b'
    r'|\b\d+\s*[x×]\s*\d+|\b\d+(?:\.\d+)?\s*(?:ml|g)\s*[x×]\s*\d+'
    r'|\b\d+\s*(?:pcs|pieces|ct|count)\b', re.I)
SIZE = re.compile(r'(\d+(?:\.\d+)?)\s*(ml|milliliters?|g|grams?|fl\s*oz|oz|mg|kg|l)\b', re.I)
STRENGTH = re.compile(r'\d+(?:\.\d+)?\s*%')

def tokens(text):
    text = unicodedata.normalize('NFKD', str(text)).casefold()
    text = ''.join(x for x in text if not unicodedata.combining(x))
    text = re.sub(r"(?<=[a-z])['’](?=[a-z])", '', text)
    text = re.sub(r'(?<=\d)(?=[a-z])', ' ', text)
    return set(re.findall(r'[a-z0-9]+', text)) - STOP

def sizes(text):
    result = set()
    for number, unit in SIZE.findall(text or ''):
        unit = re.sub(r'\s+', '', unit.lower())
        aliases = {'milliliter': 'ml', 'milliliters': 'ml', 'gram': 'g', 'grams': 'g'}
        result.add((Decimal(number), aliases.get(unit, unit)))
    return result

def strengths(text):
    return {Decimal(x.replace('%', '').strip()) for x in STRENGTH.findall(text or '')}

def match_product(title, brand, name):
    if not title or not brand or not name:
        return False
    title_tokens = tokens(title)
    brand_tokens = tokens(brand)
    name_tokens = tokens(name) - brand_tokens
    # Require the brand and every substantive name token; prefer missing offers to false matches.
    if not brand_tokens or not name_tokens or not (brand_tokens | name_tokens) <= title_tokens:
        return False
    if PACK.search(title) and not PACK.search(name):
        return False
    expected_strengths = strengths(name)
    if expected_strengths and expected_strengths != strengths(title):
        return False
    expected_sizes = sizes(name)
    if expected_sizes and not expected_sizes <= sizes(title):
        return False
    return True

def extract_price(value, market):
    """Accept one positive price in the selected market only; reject ranges and foreign currencies."""
    if not isinstance(value, str) or market not in MARKETS:
        return None
    text = value.strip().replace('\u00a0', ' ')
    prefixes = {
        'in': r'(?:₹|INR|Rs\.?|Rs)\s*',
        'ca': r'(?:CA\$|C\$|CAD|\$)\s*',
        'us': r'(?:US\$|USD|\$)\s*',
    }
    currency = MARKETS[market]['currency']
    number = r'(\d[\d,]*(?:\.\d{1,2})?)'
    m = re.fullmatch(prefixes[market] + number, text, re.I)
    if not m:
        m = re.fullmatch(number + r'\s*' + currency, text, re.I)
    if not m:
        return None
    try:
        amount = Decimal(m.group(1).replace(',', '')).quantize(Decimal('0.01'))
        return amount if 0 < amount < Decimal('100000000') else None
    except InvalidOperation:
        return None

def safe_offer_url(value):
    """Only ordinary HTTPS destinations; never resolve them server-side."""
    if not isinstance(value, str) or len(value) > 2000 or any(c.isspace() for c in value):
        return ''
    try:
        parsed = urlsplit(value)
        host = (parsed.hostname or '').lower()
        if parsed.scheme != 'https' or parsed.username or parsed.password or parsed.port not in (None, 443):
            return ''
        if any(host == domain or host.endswith('.' + domain) for domain in RETAILERS):
            return value
        # Only Google product/shopping routes, never generic redirect endpoints.
        google_hosts = {'google.com', 'www.google.com', 'google.co.in', 'www.google.co.in', 'google.ca', 'www.google.ca'}
        if host in google_hosts:
            params = parse_qs(parsed.query, max_num_fields=100)
            if not {'url', 'adurl', 'redirect', 'redirect_uri', 'dest', 'destination', 'continue', 'next'} & set(params):
                if parsed.path.startswith('/shopping/product/') or parsed.path.startswith('/shopping/'):
                    return value
                if parsed.path == '/search' and (
                    'prds' in params or params.get('tbm') == ['shop']
                    or params.get('udm') == ['28'] or 'oshop' in ''.join(params.get('ibp', []))
                ):
                    return value
    except (ValueError, TypeError):
        pass
    return ''

def listing_market_mismatch(url, market):
    """A Google listing may explicitly point to a different country."""
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        if (parsed.hostname or '').lower() in {
            'google.com', 'www.google.com', 'google.co.in', 'www.google.co.in',
            'google.ca', 'www.google.ca',
        }:
            countries = parse_qs(parsed.query, max_num_fields=100).get('gl', [])
            return any(country.lower() != market for country in countries)
    except (ValueError, TypeError):
        return False
    return False


def identify_retailer(source, url):
    host = (urlsplit(url).hostname or '').lower()
    for domain, name in RETAILERS.items():
        if host == domain or host.endswith('.' + domain):
            return name
    return str(source or 'Google Shopping listing').strip()[:100]

def availability(item):
    value = str(item.get('availability', '')).strip().casefold()
    if value in {'in stock', 'available', 'instock'} or item.get('inStock') is True:
        return True
    if value in {'out of stock', 'sold out', 'unavailable', 'outofstock'} or item.get('inStock') is False:
        return False
    return None

def parse_offers(items, brand, name, market, diagnostics=None):
    results = {}
    counts = {'returned': len(items), 'title_mismatch': 0, 'currency_or_price': 0, 'unsupported_link': 0, 'out_of_stock': 0, 'malformed': 0, 'wrong_market': 0}
    for item in items:
        if not isinstance(item, dict):
            counts['malformed'] += 1
            continue
        if listing_market_mismatch(item.get('link'), market):
            counts['wrong_market'] += 1
            continue
        title = str(item.get('title') or '')[:500]
        if not match_product(title, brand, name):
            counts['title_mismatch'] += 1
            continue
        price = extract_price(item.get('price'), market)
        if price is None:
            counts['currency_or_price'] += 1
            continue
        url = safe_offer_url(item.get('link'))
        if not url:
            counts['unsupported_link'] += 1
            continue
        retailer = identify_retailer(item.get('source'), url)
        stock = availability(item)
        if stock is False:
            counts['out_of_stock'] += 1
            continue
        key = (retailer.casefold(), url, title.casefold())
        offer = dict(retailer=retailer, price=price, url=url, title=title, in_stock=stock)
        if key not in results or price < results[key]['price']:
            results[key] = offer
    if diagnostics is not None:
        diagnostics.update(counts, accepted=len(results))
    return sorted(results.values(), key=lambda x: (x['price'], x['retailer']))

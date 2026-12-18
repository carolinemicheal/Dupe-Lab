# 🧬 Dupe Lab — AI Skincare Dupe Finder

A production-ready Django web application that uses machine learning to analyze skincare product ingredient compositions and recommend cheaper alternatives (dupes).

Demo Link: [![Live Demo](https://img.shields.io/badge/Live_Demo-Launch_Dupe_Lab-brightgreen?style=for-the-badge)](https://dupe-lab-d4h1.onrender.com/)

---

## ✨ Features

| Feature | Description |
|---|---|
| **AI Dupe Finder** | TF-IDF + cosine similarity engine finds products with matching ingredient profiles |
| **Budget Dupe Detection** | Highlights products that are ≥75% similar AND cheaper than the original |
| **Dupe Score** | Combined metric: 70% ingredient similarity + 30% price advantage |
| **Ingredient Explorer** | Browse and search a curated ingredient dictionary with benefits, risks, and safety flags |
| **Safety Checker** | Paste any ingredient list — flags fragrances, parabens, sulfates, formaldehyde releasers, etc. |
| **Similarity Map** | Interactive t-SNE scatter plot: products cluster by ingredient similarity |
| **Ingredient Modal** | Click any ingredient chip on a product page to get instant info |
| **Skin Type Filtering** | Filter recommendations by dry / oily / sensitive / combination / normal |
| **REST API** | Full JSON API for all core features |
| **Admin Panel** | Upload CSVs, manage products and ingredients, rebuild similarity cache |

---

## 🚀 Quick Start

### 1. Clone and set up environment

```bash
git clone <repo>
cd ai_skincare_dupe_finder

python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env — at minimum set SECRET_KEY
```

### 3. Initialize database

```bash
python manage.py migrate
python manage.py createsuperuser
```

### 4. Load sample data

```bash
# Load the 68-product seed catalog (33 legacy + 35 brand-sourced products)
python manage.py load_products

# Seed ingredient descriptions
python manage.py seed_ingredients

# Build ingredient similarity cache (the ML step)
python manage.py build_similarity_cache
```

### 5. Run the development server

```bash
python manage.py runserver
```

Visit: **http://127.0.0.1:8000**

---

## 📁 Project Structure

```
ai_skincare_dupe_finder/
├── manage.py
├── requirements.txt
├── data/
│   └── skincare_products.csv          # Seed catalog (68 products)
│
├── ai_skincare_dupe_finder/
│   ├── settings.py                    # Django settings
│   └── urls.py                        # Root URL config
│
├── apps/
│   ├── products/                      # Core product models, search, views
│   │   ├── models.py                  # Product + SimilarityCache models
│   │   ├── views.py                   # Search, detail, autocomplete
│   │   ├── serializers.py             # DRF serializers
│   │   └── management/commands/
│   │       ├── load_products.py       # CSV import command
│   │       └── build_similarity_cache.py  # ML cache builder
│   │
│   ├── ingredients/                   # Ingredient dictionary + safety
│   │   ├── models.py                  # Ingredient model
│   │   ├── safety.py                  # Safety checker module
│   │   ├── views.py                   # Explorer, detail, safety checker
│   │   └── management/commands/
│   │       └── seed_ingredients.py    # Pre-populate ingredient data
│   │
│   ├── recommendations/               # ML similarity engine
│   │   ├── similarity_engine.py       # TF-IDF + cosine similarity pipeline
│   │   └── views.py                   # Dupe finder views + API
│   │
│   └── visualization/                 # t-SNE map
│       └── views.py                   # Map page + API endpoint
│
└── templates/
    ├── base.html                      # Navigation, styles, shared JS
    ├── products/
    │   ├── home.html                  # Landing page
    │   ├── product_list.html          # Searchable product grid
    │   └── product_detail.html        # Product + ingredients + quick dupes
    ├── recommendations/
    │   └── dupe_finder.html           # Full dupe results page
    ├── ingredients/
    │   ├── explorer.html              # Ingredient browsing
    │   ├── detail.html                # Single ingredient page
    │   └── safety_checker.html        # Safety analysis tool
    └── visualization/
        └── ingredient_map.html        # t-SNE scatter plot
```

---

## 🧠 ML Pipeline

### Similarity Engine (`apps/recommendations/similarity_engine.py`)

```
Raw ingredient text
       │
       ▼
tokenize_ingredients()
  • Lowercase & strip
  • Remove concentrations "(2%)"
  • Apply synonym normalization (aqua→water, glycerol→glycerin, etc.)
  • Filter stopwords
       │
       ▼
build_feature_matrix()
  • TF-IDF vectorizer (unigrams + bigrams)
  • min_df=1, max_df=0.95, sublinear_tf=True
  • Output: sparse matrix (n_products × n_features)
       │
       ▼
compute_similarity()
  • Pairwise cosine similarity
  • Output: n×n float32 matrix
       │
       ▼
find_top_similar_products()       find_cheaper_dupes()
  • Filter by min_similarity          • similarity ≥ 0.75
  • Optional skin type filter          • price < original
  • Sort by dupe_score                 • Sort by dupe_score
       │
       ▼
dupe_score = similarity(0.7) + price_advantage(0.3) × 100
```

### t-SNE Map
- TF-IDF matrix → TruncatedSVD (50 components) → t-SNE (2D)
- Rendered as Chart.js scatter plot with custom tooltips
- Color-coded by product category

---

## 🔌 REST API

| Endpoint | Method | Description |
|---|---|---|
| `/api/search-product/` | GET | Search products by name/brand |
| `/api/products/<id>/` | GET | Full product detail |
| `/recommendations/api/get-similar-products/` | GET | Similar products (ML) |
| `/recommendations/api/get-cheaper-dupes/` | GET | Budget dupes only |
| `/api/ingredient-info/` | GET | Ingredient info by name |
| `/api/safety-check/` | POST | Safety analysis |
| `/visualization/api/ingredient-map-data/` | GET | t-SNE coordinates |

### Example: Find dupes for product ID 1
```bash
curl "http://127.0.0.1:8000/recommendations/api/get-cheaper-dupes/?product_id=1"
```

---

## 📊 Loading Your Own Dataset

Your CSV should have these columns:

```csv
product_category, brand, product_name, price, rank, ingredients, skin_type
moisturizer, CeraVe, Moisturizing Cream, 16.99, 4.7, "Water, Glycerin, Niacinamide...", dry|sensitive
```

- `skin_type`: pipe-separated flags (`dry|oily|sensitive|normal|combination`)
- `ingredients`: comma-separated INCI ingredient list

```bash
python manage.py load_products --csv /path/to/your/dataset.csv --clear
python manage.py build_similarity_cache
```

---

## 🗄️ Database

Default: **SQLite** (zero setup, perfect for development)

For production, set `DATABASE_URL` in `.env`:
```
DATABASE_URL=postgresql://user:password@localhost:5432/dupe_lab
```

---

## ⚙️ Environment Variables (`.env`)

```env
SECRET_KEY=your-secret-key-here
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
DATABASE_URL=                          # Leave blank for SQLite
```

---

## 🏭 Production Deployment

```bash
DEBUG=False
python manage.py collectstatic --no-input
gunicorn ai_skincare_dupe_finder.wsgi:application --workers 4
```

Static files are served by **WhiteNoise** (configured in settings).

---

## 🛠️ Admin Panel

Visit `/admin/` and log in with your superuser account.

Admin actions:
- **Products**: Add, edit, import products; rebuild similarity cache
- **Ingredients**: Manage ingredient dictionary, risk levels, flags
- **Similarity Cache**: View computed similarity pairs

---

## 📦 Key Dependencies

| Package | Purpose |
|---|---|
| `Django 4.2` | Web framework |
| `djangorestframework` | REST API |
| `scikit-learn` | TF-IDF, cosine similarity, t-SNE |
| `pandas` | Data manipulation for CSV import |
| `numpy` | Numerical operations |
| `whitenoise` | Static file serving |
| `Chart.js` (CDN) | t-SNE scatter plot |
| `Tailwind CSS` (CDN) | Utility-first styling |

---

## 🧪 Running Tests

```bash
python manage.py test apps.products apps.ingredients apps.recommendations
```

---

## 📝 License

MIT — free to use and modify for personal and commercial projects.

---

*Built with ❤️ for skincare nerds and budget-conscious beauty enthusiasts.*


## Retailer price comparison (Dupe Lab 2.0 — first release)

A product detail page can check retailer listings through the Serper Google Shopping
API. India (INR) is the default market; the country selector also supports Canada
and the United States. Click **Check prices** to make an on-demand lookup.
Each result gives its retailer, exact listing title, currency, listed price, link,
and availability if the provider reports it. Prices are search listings, not
checkout quotes. Package sizes, taxes, shipping, stock and formulations can vary;
a lowest listing is not a verified lowest unit price.

### Configuration

Set `SERPER_API_KEY` in your local `.env` or Render Environment Variables, not
in GitHub source code. Leave it blank if lookup is not configured. The app will
continue to work and report that live lookup is unavailable. No sample offers
are fabricated. A provider account and sufficient query credits are required.

```bash
python manage.py migrate
python manage.py load_products
python manage.py build_similarity_cache
python manage.py test apps.products
python manage.py runserver
```

On Render, configure `SERPER_API_KEY` under the service's Environment settings.
The existing Docker startup runs migrations and imports the catalog. Back up the
database before deploying. A persistent PostgreSQL database (or a suitable
persistent disk) is necessary for listings and other data to survive restarts.

- The latest batch of listings is shown, sorted by listed price; historic rows are retained.
- Results older than 24 hours are marked stale. Recently checked products reuse their
  snapshot for 30 minutes; unsuccessful lookups also have a cooldown. Version 2.3 stores cooldowns and
  outbound shopping request counts in the database; persistent shared storage is
  required to retain these across restarts and workers.
- Country and currency are stored per snapshot; older rows without reliable metadata
  are preserved but excluded from live comparisons. Foreign-currency results,
  obvious multipacks and incompatible listed strengths/sizes are rejected.
- The original bundled CSV prices were previously shown with dollar signs; this
  release explicitly labels them USD as an assumption based on that display and
  the US-style values. They remain unverified **catalog reference prices**,
  not current prices. Custom CSVs should supply an explicit `currency` column
  (INR, USD, CAD); omission marks the currency unknown. No exchange rates are assumed.
- Similarity is displayed as a percentage consistently. Budget dupes use same-currency
  catalog reference prices and the existing 75% similarity threshold. Live retailer
  listings are deliberately separate. Version 2.3 adds a separate local unit-price
  comparison and live savings ranking.
- The conservative match may omit legitimate offers. Exact SKU/EAN and size
  metadata should be added to the catalog for greater reliability.

To refresh stale products in a country from an authorized terminal:

```bash
python manage.py refresh_prices --market in --limit 10
```

This consumes provider query credits, so schedule only when needed. The read-only
endpoint `GET /api/products/<id>/prices/?market=in` returns the stored current
snapshot (including staleness and currency) without consuming any provider credit.
The refresh endpoint accepts a CSRF-protected POST. It does not download arbitrary
retailer URLs on the server.

### Verification

Tests use synthetic shopping responses and a temporary SQLite database. An API key
is needed for an end-to-end real-provider test; no live retailer prices are asserted
in the tests.

### Country-based browse (2.0.1)

The Browse Products country selector does not filter out products whose catalog
reference price is in a different currency. Cards show the lowest recently saved
retailer listing in the selected market, or "Local price not checked". The
separate catalog reference remains visible. Price ranges use only recent
market listings, while price sorting leaves unchecked products last. Searching
the catalog never consumes Serper credits: open a product and select Check prices.

Price refresh logs only counts of matched or rejected listings, including currency,
title and unsupported-link failures. This helps diagnose empty provider responses
without logging API keys or raw URLs. Google Shopping listing links and additional
known Indian retailers are supported. No arbitrary redirects are resolved.

### India-first discovery and expanded ingredient catalog (2.1)

- Browse puts selected Indian-origin skincare brands first for India. The
  **Indian brands** filter is distinct from **Made in India**, which requires
  separately confirmed product manufacturing origin.
- Discover products at `/discover-products/`. Search for any Indian or
  international brand or product name (including those not in the seed CSV).
  Brand shortcuts prefill the search; only the explicit **Search retailers**
  button sends a request to the shopping provider.
- Results show retailer-reported titles, prices in the selected market, source
  links, availability if known, and retrieval time. Results are relevant
  shopping listings, **not equivalent SKUs or verified ingredient matches**.
  External Google Shopping search is available even when the API returns no
  usable listings.
- Discovery responses are cached for six hours, with a default limit of 30
  uncached requests per UTC day (`DISCOVERY_DAILY_LIMIT`). This is per cache,
  not an account-wide provider quota; the default single-worker Render service
  has a process-local cache. Use shared cache and provider-level quotas before
  scaling or allowing high public traffic.
- The 2.2 seed catalog includes 35 products with dated full ingredient
  declarations sourced from brand product pages (23 new, two corrected, ten
  previously sourced). New products have no invented
  prices, ratings, or skin-type suitability flags. Source URL and review date
  are displayed on detail pages and exposed by the detail API; 33 original entries
  remain labeled as unsourced legacy catalog data. The two corrected formulas
  no longer carry reference prices or ratings from the old formulas. Brand formulas can
  differ by market, size, or batch, so check packaging. No claim of exhaustive
  coverage or clinical equivalence is made.
- To add more reviewed formulas, include the optional CSV columns
  `ingredient_source_url` (HTTPS), `ingredient_checked_on` (YYYY-MM-DD), and
  `made_in_india` (yes/no when confirmed). Use actual full ingredient labels,
  not the synthetic product generator. Import without `--clear` and rebuild
  the similarity cache; this preserves existing products and price history.
  A non-destructive migration adds the provenance fields.

### Market-confirmed shopping and catalog validation (2.2)

- Shopping sends the selected country explicitly, with up to 40 results per
  request. If the provider echoes a different country, the response is rejected.
  Google Shopping URLs explicitly referencing a different country are also
  rejected. Discovery preserves different retailers even for shared product
  links; when the provider confirms the country but omits a listing URL,
  discovery can display the reported price with a clearly labeled search link.
  Exact product price history still requires an accepted listing link.
- To expand the ingredient catalog in reviewed batches, validate the CSV before
  importing. Validation checks required fields, duplicate brand/name pairs,
  categories, price/rating fields and dated HTTPS source URLs. It cannot verify
  the ingredient list against the source automatically.
  ```bash
  python manage.py validate_catalog
  python manage.py validate_catalog --csv new_products.csv --require-source
  python manage.py load_products --csv new_products.csv
  python manage.py build_similarity_cache
  ```
  Use a backup before production imports. Do not use `--clear` for additions.
  The catalog is not exhaustive; only documented formulas should be added to
  ingredient comparisons. Shopping discovery does not automatically create
  catalog entries.

### Pricing-first update (2.3)

- **No automatic refresh is started on deploy.** The owner can manually check
  individual products as before, or select products in Django Admin → Products
  and choose **Check India prices (up to 3 selected products; uses API requests)**.
  The action skips recent checks and rotates products without a recent attempt.
  A terminal operator can use `python manage.py refresh_prices --market in --limit 10`.
- The request budget is stored in the database: `SERPER_DAILY_REQUEST_LIMIT`
  defaults to 30 total outbound shopping requests per UTC day, including discovery
  and individual product checks. `PRICE_BATCH_DAILY_LIMIT` defaults to 10 of
  those requests from batches. Failed provider requests are counted; the provider
  may charge multiple credits per request. These are request caps, **not**
  financial or account-wide provider limits. Use persistent shared PostgreSQL
  (or persistent storage for one SQLite service); database resets also reset
  the counts. Admin displays read-only request and attempt records.
- To opt in later, set `AUTO_PRICE_REFRESH_ENABLED=True` and separately configure
  a scheduled job to run `python manage.py refresh_prices --market in --limit 10 --scheduled`.
  A scheduled command does nothing when the flag is false. No scheduler, paid
  cron service, deployment hook or background process is created by this release.
  Ensure the scheduled job shares the web app's database. The default is off.
- Product cards show the current market's lowest listed amount, retailer and
  coverage count; a **Recent prices only** filter excludes unpriced items. Older
  prices, failed checks and no reliable matches are labeled. Never convert
  currencies or fill missing prices with estimated prices.
- Individual listings with a single explicit numeric g/ml package size include
  price per 100 g/ml. For live dupe savings, only compare fresh matching listings
  (24h), the same market/currency and product category, the configured
  ingredient similarity threshold, and identical units (g vs g or ml vs ml).
  Normalize to per 100 g/ml even if package quantities differ. No comparison
  from missing/ambiguous sizes, multipacks, out-of-stock results, or catalog
  references. Stock and checkout price still need retailer verification.
  View `/recommendations/api/get-cheaper-dupes/?product_id=ID&market=in` for
  the live price comparison; omitting market preserves the older catalog API.
- The new database migration adds only request counters and attempt tracking;
  it does not delete existing products or history. Product images and further
  catalog expansion are deliberately deferred while pricing is prioritized.

### Discovery-to-catalog price reuse (2.4)

- An explicitly submitted discovery search can now record existing catalog
  title matches without additional API requests. Only fresh provider responses
  confirming the market are eligible. Matching requires a unique full normalized
  brand/product identity and the same strengths, as well as the catalog's
  package size if specified. Obvious multipacks, ambiguous matches, different
  variants, linkless results, generic search links and out-of-stock results are
  not recorded. No catalog products or ingredients are created or modified.
- Matched discovery offers are stored as their own source-marked batch with
  the original retrieval time. Reopening cached discovery results does not
  write new history rows or extend freshness. A recent dedicated product
  search takes precedence over a discovery batch for price cards, filters and
  live savings; other recent discovery offers remain separately visible on
  the product page. Without a recent dedicated search, a recent discovery
  match can fill a missing local price. A title match is not a verified SKU or
  ingredient equivalence. Unit-price savings still require clear package sizes.
- Automatic refresh remains disabled and no new scheduler is created.
  Persistent database storage is **required** for paid search observations
  and request counters to survive Render restarts or deployments. A free
  service's ephemeral SQLite database will lose these records when replaced.
  Confirm persistent storage before running bulk paid lookups.

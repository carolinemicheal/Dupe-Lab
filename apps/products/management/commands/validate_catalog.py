"""Read-only validation for catalog CSV files, before bulk importing."""
import csv
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import URLValidator

from apps.products.models import Product
from .load_products import DEFAULT_CSV


class Command(BaseCommand):
    help = 'Validate a catalog CSV before import (no database changes)'

    def add_arguments(self, parser):
        parser.add_argument('--csv', default=str(DEFAULT_CSV))
        parser.add_argument('--require-source', action='store_true',
                            help='Require dated HTTPS ingredient provenance for every row')

    def handle(self, *args, **options):
        path = Path(options['csv'])
        if not path.is_file():
            raise CommandError(f'CSV file not found: {path}')
        categories = dict(Product.CATEGORY_CHOICES)
        seen = set()
        problems = []
        sourced = count = 0
        with path.open(newline='', encoding='utf-8-sig') as f:
            reader = csv.DictReader(f)
            if not {'brand', 'product_name', 'ingredients', 'product_category'} <= set(reader.fieldnames or []):
                raise CommandError('CSV needs brand, product_name, ingredients and product_category columns.')
            for num, row in enumerate(reader, start=2):
                count += 1
                def x(key):
                    return (row.get(key) or '').strip()
                def error(message):
                    problems.append(f'Row {num}: {message}')
                if None in row:
                    error('extra unnamed CSV fields')
                brand, name, ingredients = x('brand'), x('product_name'), x('ingredients')
                if not brand or not name or not ingredients:
                    error('missing brand, product name, or ingredients')
                if len(brand) > 200 or len(name) > 500:
                    error('brand or product name too long')
                key = tuple(' '.join(v.casefold().split()) for v in (brand, name))
                if key in seen:
                    error('duplicate brand/product within CSV')
                seen.add(key)
                if x('product_category').lower() not in categories:
                    error('unsupported product category')
                url, checked = x('ingredient_source_url'), x('ingredient_checked_on')
                if options['require_source'] and not (url and checked):
                    error('dated ingredient source required')
                if url or checked:
                    try:
                        URLValidator(schemes=['https'])(url)
                        if len(url) > 1000 or urlsplit(url).username or urlsplit(url).password:
                            raise ValueError
                        if date.fromisoformat(checked) > date.today():
                            raise ValueError
                    except (ValueError, ValidationError):
                        error('invalid ingredient source URL or check date')
                    else:
                        sourced += 1
                for field, upper in [('price', Decimal('99999999.99')), ('rank', Decimal(5))]:
                    if x(field):
                        try:
                            value = Decimal(x(field).replace('$', '').replace(',', ''))
                            if not value.is_finite() or not 0 <= value <= upper:
                                raise InvalidOperation
                        except InvalidOperation:
                            error(f'invalid {field}')
                if x('currency').upper() not in {'', 'INR', 'USD', 'CAD', 'UNK'}:
                    error('unsupported currency')
                if x('made_in_india').lower() not in {'', 'yes', 'no', 'true', 'false', '1', '0'}:
                    error('invalid made_in_india flag')
        if count == 0:
            raise CommandError('CSV contains no products.')
        if problems:
            for problem in problems[:30]:
                self.stderr.write(problem)
            raise CommandError(f'{len(problems)} catalog checks failed; no products imported.')
        self.stdout.write(self.style.SUCCESS(
            f'Validated {count} catalog products ({sourced} with dated source URLs). No database changes.'))

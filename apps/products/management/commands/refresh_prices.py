from django.core.management.base import BaseCommand, CommandError
from apps.products.price_fetcher import refresh_all_prices, PriceLookupError
from apps.products.price_matching import MARKETS

class Command(BaseCommand):
    help = 'Refresh prices for stale products via Serper API'

    def add_arguments(self, parser):
        parser.add_argument('--market', choices=MARKETS, default='in')
        parser.add_argument('--limit', type=int, default=100,
                            help='Max number of products to update')

    def handle(self, *args, **options):
        limit   = options['limit']
        self.stdout.write(f'Refreshing prices for up to {limit} products...')
        if not 1 <= limit <= 1000:
            raise CommandError('Limit must be between 1 and 1000')
        try:
            updated = refresh_all_prices(limit=limit, market=options['market'])
        except PriceLookupError as exc:
            raise CommandError(str(exc))
        self.stdout.write(
            self.style.SUCCESS(f'Done. Updated prices for {updated} products.')
        )
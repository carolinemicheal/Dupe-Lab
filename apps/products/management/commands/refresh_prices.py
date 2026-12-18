from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from apps.products.price_fetcher import refresh_price_batch, PriceLookupError
from apps.products.price_matching import MARKETS


class Command(BaseCommand):
    help = 'Manually refresh stale prices within the persistent daily request budget'

    def add_arguments(self, parser):
        parser.add_argument('--market', choices=MARKETS, default='in')
        parser.add_argument('--limit', type=int, default=10, help='Maximum products to attempt (1–100)')
        parser.add_argument('--scheduled', action='store_true',
                            help='Run only if AUTO_PRICE_REFRESH_ENABLED is explicitly enabled')

    def handle(self, *args, **options):
        if options['scheduled'] and not settings.AUTO_PRICE_REFRESH_ENABLED:
            self.stdout.write('Scheduled refresh disabled. No API requests made.')
            return
        limit = options['limit']
        if not 1 <= limit <= 100:
            raise CommandError('Limit must be between 1 and 100')
        self.stdout.write(f'Refreshing up to {limit} stale products in {options["market"]}...')
        try:
            result = refresh_price_batch(limit=limit, market=options['market'])
        except PriceLookupError as exc:
            raise CommandError(str(exc))
        self.stdout.write(
            f'Updated: {result["updated"]}; no matches: {result["no_matches"]}; '
            f'skipped: {result["skipped"]}; eligible remaining: {result["remaining"]}.'
        )
        if result['error']:
            self.stdout.write(self.style.WARNING('Stopped: ' + result['error']))

"""Populate the isolated local comparison book with the Tally stock examples."""
from uuid import NAMESPACE_URL, uuid5

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from accounts.models import User
from accounting.models import Book
from accounting.scope import _company
from accounting.stock_api import move_stock
from accounting.stock_models import StockEntry, StockMaster, StockProduct


class Command(BaseCommand):
    help = 'Seed the isolated SQLite NavaPack ERP Comparison Sample stock book.'

    def handle(self, *args, **options):
        if connection.vendor != 'sqlite':
            raise CommandError('This sample command only runs against local SQLite.')
        book = Book._base_manager.filter(company='NavaPack ERP Comparison Sample').first()
        if not book or book.pk == 1 or book.closed_through:
            raise CommandError('An open, separate comparison book is required.')
        actor = User.objects.filter(is_active=True, is_superuser=True).order_by('pk').first()
        if not actor:
            raise CommandError('An active administrator is required to post sample openings.')
        token = _company.set(book.pk)
        try:
            with transaction.atomic():
                unit, _ = StockMaster.objects.get_or_create(kind='unit', name='kg', defaults={'formal_name': 'Kilogram'})
                location, _ = StockMaster.objects.get_or_create(kind='godown', name='Main Location')
                groups = {name: StockMaster.objects.get_or_create(kind='group', name=name)[0]
                          for name in ('Demo Raw Materials', 'Demo Packaging', 'Demo Finished Goods')}
                samples = [
                    ('Demo LDPE Resin', '100', '5000', 'Demo Raw Materials'),
                    ('Demo PP Resin', '80', '4500', 'Demo Raw Materials'),
                    ('Demo Packing Film', '40', '7000', 'Demo Packaging'),
                    ('Demo Printed Film Roll', '60', '9000', 'Demo Finished Goods'),
                    ('Demo Plain Film Roll', '50', '8000', 'Demo Finished Goods'),
                ]
                for name, quantity, rate, group in samples:
                    product, created = StockProduct.objects.get_or_create(
                        sku='COMPARISON-' + name.upper().replace(' ', '-'),
                        defaults={'name': name, 'unit': unit, 'group': groups[group]})
                    if not created:
                        if not StockEntry.objects.filter(product=product, kind='opening').exists():
                            raise CommandError('An existing sample item has no opening; review it before posting.')
                        continue
                    move_stock({'commandId': str(uuid5(NAMESPACE_URL, f'comparison-stock:{book.pk}:{name}')),
                                'kind': 'opening', 'number': f'COMP-OPEN-{product.pk}',
                                'date': str(book.start_date), 'product': product.pk, 'godown': location.pk,
                                'quantity': quantity, 'unitRate': rate,
                                'totalCost': str(int(quantity) * int(rate)),
                                'notes': 'Tally comparison sample opening'}, actor, book)
                self.stdout.write(f'{book.company}: {len(samples)} sample items available.')
        finally:
            _company.reset(token)

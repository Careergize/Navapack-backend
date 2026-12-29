"""Add idempotent P&L examples to the isolated local comparison book."""
from uuid import NAMESPACE_URL, uuid5

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from accounts.models import User
from accounting.models import Account, Book, Document
from accounting.scope import _company
from accounting.services import post


class Command(BaseCommand):
    help = 'Add local comparison-only P&L journals to the sample book.'

    def handle(self, *args, **options):
        if connection.vendor != 'sqlite':
            raise CommandError('This command only runs on local SQLite.')
        book = Book.all_objects.filter(company='NavaPack ERP Comparison Sample').first()
        if not book or book.pk == 1 or book.closed_through or book.start_date.isoformat() > '2026-04-01':
            raise CommandError('An open, separate comparison book is required.')
        actor = User.objects.filter(is_active=True, is_superuser=True).order_by('pk').first()
        if not actor:
            raise CommandError('An active administrator is required.')
        token = _company.set(book.pk)
        try:
            with transaction.atomic():
                purchase = Account.objects.get(name='Sample Purchases', kind='expense')
                expense = Account.objects.get(name='Sample Utilities', kind='expense')
                cash = Account.objects.get(code='2:1100' if book.pk == 2 else f'{book.pk}:1100')
                for number, debit, amount in [
                    ('COMP-PNL-PUR-001', purchase, '100'),
                    ('COMP-PNL-EXP-001', expense, '75'),
                ]:
                    command = uuid5(NAMESPACE_URL, f'navapack-pnl-comparison:{book.pk}:{number}')
                    if Document.objects.filter(command=command).exists():
                        continue
                    post({'commandId': str(command), 'kind': 'journal', 'number': number,
                          'date': '2026-04-01', 'currency': book.currency,
                          'notes': 'Local Tally comparison sample',
                          'lines': [{'account': debit.pk, 'debit': amount, 'credit': '0'},
                                    {'account': cash.pk, 'debit': '0', 'credit': amount}]}, actor)
                self.stdout.write('Local comparison P&L samples are available.')
        finally:
            _company.reset(token)

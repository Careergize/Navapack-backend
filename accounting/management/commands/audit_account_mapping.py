from collections import Counter
from decimal import Decimal

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Sum

from accounting.models import Account, AccountGroup, Book, JournalLine, ValueMovement
from accounting.scope import _company


class Command(BaseCommand):
    help = 'Read-only check of account groups, journal balance and inventory valuation by book.'

    def add_arguments(self, parser):
        parser.add_argument('--book', type=int, help='Check one company ID')

    def handle(self, *args, **options):
        books = Book.all_objects.all().order_by('pk')
        if options['book']:
            books = books.filter(pk=options['book'])
        errors = 0
        for book in books:
            token = _company.set(book.pk)
            try:
                groups = {g.pk: g for g in AccountGroup.objects.all()}
                issues = Counter()
                for group in groups.values():
                    seen, current = set(), group.pk
                    while current is not None:
                        if current in seen:
                            issues['group cycles'] += 1
                            break
                        seen.add(current)
                        parent = groups.get(current)
                        if parent is None:
                            issues['cross-company or missing group parents'] += 1
                            break
                        if parent.kind != group.kind:
                            issues['group parent kind mismatches'] += 1
                        current = parent.parent_id
                for account in Account.objects.all():
                    group = groups.get(account.group_id)
                    if account.group_id is not None and group is None:
                        issues['cross-company or missing ledger groups'] += 1
                    elif group and group.kind != account.kind:
                        issues['ledger group kind mismatches'] += 1
                for row in JournalLine.objects.values('document_id').annotate(dr=Sum('debit'), cr=Sum('credit')):
                    if (row['dr'] or Decimal(0)) != (row['cr'] or Decimal(0)):
                        issues['unbalanced documents'] += 1
                stock = ValueMovement.objects.aggregate(value=Sum('value'))['value'] or Decimal(0)
                inventory = JournalLine.objects.filter(account_id=(str(book.pk) + ':1400' if book.pk != 1 else '1400')).aggregate(
                    dr=Sum('debit'), cr=Sum('credit'))
                posted = (inventory['dr'] or Decimal(0)) - (inventory['cr'] or Decimal(0))
                if stock != posted:
                    issues['inventory valuation versus inventory ledger differences'] += 1
                self.stdout.write(f'Book {book.pk}: ' + (', '.join(f'{k}: {v}' for k, v in issues.items()) or 'OK'))
                errors += sum(issues.values())
            finally:
                _company.reset(token)
        if errors:
            raise CommandError(f'{errors} mapping or reconciliation issue(s) require review.')

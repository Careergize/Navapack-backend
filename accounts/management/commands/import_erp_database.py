"""Import an existing SQLite ERP into a freshly migrated integrated database."""
from contextlib import closing
from pathlib import Path
import sqlite3
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

PREFIXES = ('accounts_', 'erp_', 'inventory_', 'accounting_', 'quotations_', 'finance_gateway_')
SEED_TABLES = {
    'accounts_role', 'accounts_role_permissions', 'erp_unit', 'erp_finishedstockitem',
    'inventory_rawmaterial', 'inventory_rawmovement', 'inventory_cataloguesequence',
    'inventory_cataloguecodereservation',
    'accounting_accountgroup', 'accounting_account', 'accounting_vouchertype',
}


class Command(BaseCommand):
    help = 'Import ERP SQLite data once into an unused ERP schema; HR/marketing data is preserved.'

    def add_arguments(self, parser):
        parser.add_argument('source')

    def handle(self, source, **options):
        source = Path(source).resolve()
        if connection.vendor != 'sqlite' or not source.is_file():
            raise CommandError('This importer requires an existing SQLite source and SQLite destination.')
        if source == Path(connection.settings_dict['NAME']).resolve():
            raise CommandError('Source and destination must be different databases.')
        quote = connection.ops.quote_name
        with closing(sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)) as src:
            src.row_factory = sqlite3.Row
            src.execute('BEGIN')  # Consistent read-only snapshot, including WAL data.
            source_tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            tables = sorted(t for t in connection.introspection.table_names() if t.startswith(PREFIXES))
            if not {'accounts_user', 'erp_unit', 'inventory_rawmaterial'} <= source_tables:
                raise CommandError('Source is not a migrated ERP database.')
            for table in sorted(source_tables - set(tables)):
                if table.startswith(PREFIXES) and src.execute(f'SELECT COUNT(*) FROM {quote(table)}').fetchone()[0]:
                    raise CommandError(f'Source contains records in unsupported table {table}; refusing a partial import.')
            with connection.cursor() as cursor:
                for table in tables:
                    cursor.execute(f'SELECT COUNT(*) FROM {quote(table)}')
                    if cursor.fetchone()[0] and table not in SEED_TABLES:
                        raise CommandError(f'ERP schema already contains records in {table}; refusing to overwrite.')
                # Seed rows must still be untouched reference data.
                cursor.execute('SELECT COUNT(*) FROM inventory_rawmovement WHERE created_by_id IS NOT NULL')
                if cursor.fetchone()[0]:
                    raise CommandError('Inventory has user-created movements; refusing to overwrite.')

            counts = {}
            with connection.constraint_checks_disabled(), transaction.atomic():
                ct_map = {}
                for row in src.execute('SELECT * FROM django_content_type'):
                    ct, _ = ContentType.objects.get_or_create(app_label=row['app_label'], model=row['model'])
                    ct_map[row['id']] = ct.pk
                permission_map = {}
                for row in src.execute('SELECT * FROM auth_permission'):
                    perm, _ = Permission.objects.get_or_create(content_type_id=ct_map[row['content_type_id']], codename=row['codename'], defaults={'name': row['name']})
                    permission_map[row['id']] = perm.pk
                group_map = {}
                for row in src.execute('SELECT * FROM auth_group'):
                    group, _ = Group.objects.get_or_create(name='ERP: ' + row['name'])
                    group_map[row['id']] = group.pk
                for row in src.execute('SELECT * FROM auth_group_permissions'):
                    Group.objects.get(pk=group_map[row['group_id']]).permissions.add(permission_map[row['permission_id']])
                with connection.cursor() as cursor:
                    for table in tables:
                        cursor.execute(f'DELETE FROM {quote(table)}')
                    for table in tables:
                        if table not in source_tables:
                            continue
                        rows = list(src.execute(f'SELECT * FROM {quote(table)}'))
                        if not rows:
                            counts[table] = 0
                            continue
                        columns = list(rows[0].keys())
                        target_columns = {col.name for col in connection.introspection.get_table_description(cursor, table)}
                        if not set(columns) <= target_columns:
                            raise CommandError(f'Source schema for {table} is newer than destination. Migrate first.')
                        values = []
                        for row in rows:
                            data = dict(row)
                            if 'permission_id' in data:
                                data['permission_id'] = permission_map[data['permission_id']]
                            if 'content_type_id' in data:
                                data['content_type_id'] = ct_map[data['content_type_id']]
                            if table == 'accounts_user_groups':
                                data['group_id'] = group_map[data['group_id']]
                            values.append([data[col] for col in columns])
                        cursor.executemany(
                            f'INSERT INTO {quote(table)} ({", ".join(map(quote, columns))}) VALUES ({", ".join(["%s"] * len(columns))})', values,
                        )
                        counts[table] = len(rows)
                # Validate every relationship before the transaction can commit.
                connection.check_constraints(table_names=tables)
            self.stdout.write(self.style.SUCCESS(f'Imported {sum(counts.values())} ERP records across {len(counts)} tables. Existing HR/marketing records preserved.'))

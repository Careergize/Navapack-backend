"""Versioned storage for supporting records, with immutable management history.

Operational job, stock and approval commands must use their existing services.
No generic state key can bypass their authority gates.
"""
import hashlib
import json
import re
from uuid import UUID

from django.db import IntegrityError, transaction
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied, APIException
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import SharedEntry, EntryRevision, WorkflowJob

MANAGEMENT = {'admin', 'project_manager', 'production_manager', 'accounts'}
QC = {'admin', 'qc_inspector', 'qc_supervisor'}
COMMERCIAL = {'admin', 'receptionist', 'accounts', 'production_manager', 'project_manager'}
ALL = MANAGEMENT | QC | {'receptionist', 'store_keeper', 'production_operator', 'recycling_operator'}
# (read roles, write roles, root content type)
SCOPES = {
    'work-in-progress': ({'admin', 'project_manager', 'production_manager'}, {'admin'}, list),
    'labour-job-entries': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'inhouse-waste-entries': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'inhouse-waste-items': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'inhouse-waste-rates': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'labour-job-options': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'recycled-material-entries': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'recycled-material-catalog': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'recycled-material-rates': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'recycling-materials': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'recycling-purchases': ({'admin', 'accounts', 'store_keeper', 'recycling_operator', 'production_manager', 'project_manager'}, {'admin', 'accounts', 'store_keeper', 'recycling_operator'}, list),
    'quality-state': (ALL, QC | {'production_manager'}, dict),
    'quality-schedules': (ALL, {'admin', 'qc_supervisor'}, list),
    'quality-templates': (ALL, {'admin'}, list),
    'quality-areas': (ALL, {'admin'}, list),
    'costing-estimates': (COMMERCIAL, COMMERCIAL - {'project_manager'}, list),
    'costing-prices': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, list),
    'import-price-settings': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, dict),
    'import-prices': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, list),
    'costing-mixing': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, list),
    'product-prices': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, list),
    'production-level-rates': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, dict),
    'rm-price-settings': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, dict),
    'rm-prices': (MANAGEMENT | {'receptionist', 'store_keeper'}, {'admin', 'accounts'}, list),
    # Anyone signed in may set the first daily rate. Corrections remain limited
    # to the finance roles and are appended as an auditable revision.
    'exchange-rates': (ALL, {'admin', 'accounts'}, list),
    'finished-cop-settings': (ALL, {'admin', 'accounts'}, dict),
    'commercial-prospects': (COMMERCIAL, COMMERCIAL, list),
    'commercial-company': (ALL, {'admin'}, dict),
    'commercial-terms': (COMMERCIAL, {'admin'}, list),
    'inventory-conversions': (ALL, {'admin', 'production_manager'}, list),
    'inventory-thresholds': (ALL, {'admin', 'production_manager', 'store_keeper'}, list),
    'inventory-pieces': (ALL, {'admin', 'store_keeper'}, dict),
    'master-items': (ALL, {'admin'}, list),
    'master-suppliers': (ALL, {'admin', 'store_keeper', 'project_manager', 'production_manager', 'accounts'}, list),
    'master-departments': (ALL, {'admin'}, list),
    'master-currencies': (ALL, {'admin'}, list),
    # Durable editor work, scoped to its author. Canonical quotation submission,
    # approval and delivery remain on the existing quotation services.
    'quotation-workspace': (COMMERCIAL, COMMERCIAL, list),
    'inventory-ledger': (ALL, {'admin', 'store_keeper', 'receptionist'}, dict),
    'invoices': (COMMERCIAL | {'store_keeper'}, {'admin', 'accounts', 'receptionist'}, list),
    'job-tracking': (ALL, QC | {'production_manager', 'production_operator', 'store_keeper', 'receptionist'}, dict),
    'order-links': (ALL, COMMERCIAL | {'store_keeper'}, list),
}


def role(user):
    return user.effective_role if user.is_active else ''


def permitted(user, roles, capability='view_sharedentry'):
    return user.is_active and (user.is_superuser or role(user) in roles) and user.has_perm('erp.' + capability)


def can_set_daily_exchange_rate(user):
    return user.is_active and user.is_authenticated


def canonical(content):
    try:
        encoded = json.dumps(content, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise serializers.ValidationError('Enter valid finite JSON data.')
    if len(encoded.encode()) > 2_000_000:
        raise serializers.ValidationError('This record exceeds the 2 MB limit.')
    return hashlib.sha256(encoded.encode()).hexdigest()


def validate_content(key, content, previous, user):
    if not isinstance(content, SCOPES[key][2]):
        raise serializers.ValidationError('Invalid record structure.')
    if isinstance(content, list) and (len(content) > 10000 or any(not isinstance(row, dict) for row in content)):
        raise serializers.ValidationError('Records must be a list of objects (maximum 10,000).')
    if key == 'master-currencies':
        codes = [row.get('code') for row in content]
        if (len(content) > 100 or len(codes) != len(set(codes))
                or not {'UGX', 'USD'}.issubset({row.get('code') for row in content if row.get('active') is True})
                or any(not isinstance(row.get('code'), str) or not re.fullmatch(r'[A-Z]{3}', row['code'])
                       or not isinstance(row.get('name'), str) or not 1 <= len(row['name'].strip()) <= 100
                       or type(row.get('active')) is not bool for row in content)):
            raise serializers.ValidationError('Use unique three-letter codes, names and active flags. Keep UGX and USD.')
    if key == 'production-level-rates':
        import math
        fields = {'extruder', 'printing', 'slitting', 'bagMaking'}
        if set(content) != fields or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 for value in content.values()):
            raise serializers.ValidationError('Enter nonnegative rates for all four production levels.')
        if not math.isfinite(sum(content.values())):
            raise serializers.ValidationError('Production level total exceeds calculation limits.')
    if key == 'product-prices':
        import math
        def valid_number(value, positive=False):
            return not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value >= 0 and (not positive or value > 0)
        ids, mix_ids = set(), set()
        stored_mixes = SharedEntry.objects.filter(key='costing-mixing').first()
        mixes = {row['id']: row for row in stored_mixes.content} if stored_mixes else {}
        for record in content:
            if not isinstance(record.get('id'), str) or not record['id'].strip() or record['id'] in ids:
                raise serializers.ValidationError('Product price IDs must be unique and nonempty.')
            ids.add(record['id'])
            mix_id = record.get('mixId')
            if not isinstance(mix_id, str) or mix_id not in mixes or mix_id in mix_ids:
                raise serializers.ValidationError('Choose a saved product mix once per pricing record.')
            mix_ids.add(mix_id)
            for field in ('batchKg', 'wastePercent', 'printingKg', 'overheadKg', 'ledKg', 'salesVatPercent'):
                if not valid_number(record.get(field), positive=field == 'batchKg'):
                    raise serializers.ValidationError(f'Enter a valid {field}.')
            if record['batchKg'] != 100:
                raise serializers.ValidationError('Product pricing uses a normalized 100 kg mix.')
            if not valid_number(record.get('ohDeduction', 0)):
                raise serializers.ValidationError('Enter a nonnegative OH deduction.')
            margins = record.get('margins')
            if not isinstance(margins, list) or not 1 <= len(margins) <= 100 or any(not valid_number(value) for value in margins):
                raise serializers.ValidationError('Enter between 1 and 100 nonnegative margin percentages.')
            lines = record.get('lines')
            if not isinstance(lines, list) or not 1 <= len(lines) <= 1000:
                raise serializers.ValidationError('Enter material prices.')
            line_ids = set()
            for line in lines:
                if not isinstance(line, dict) or not isinstance(line.get('id'), str) or not line['id'].strip() or line['id'] in line_ids:
                    raise serializers.ValidationError('Material price IDs must be unique.')
                line_ids.add(line['id'])
                if not isinstance(line.get('item'), str) or not line['item'].strip() or not valid_number(line.get('priceKg')) or not valid_number(line.get('vatKg')):
                    raise serializers.ValidationError('Enter material names and nonnegative price and VAT amounts.')
    if key == 'costing-mixing':
        import math
        ids = set()
        for mix in content:
            if not isinstance(mix.get('id'), str) or not mix['id'].strip() or mix['id'] in ids:
                raise serializers.ValidationError('Product mixing IDs must be unique and nonempty.')
            ids.add(mix['id'])
            if not isinstance(mix.get('product'), str) or not mix['product'].strip() or not isinstance(mix.get('colour'), str):
                raise serializers.ValidationError('Enter a product name and valid colour.')
            if 'levelIds' in mix:
                levels = mix['levelIds']
                if not isinstance(levels, list) or not 1 <= len(levels) <= 4 or any(not isinstance(level, str) or level not in {'extruder', 'printing', 'slitting', 'bagMaking'} for level in levels) or len(set(levels)) != len(levels):
                    raise serializers.ValidationError('Select unique production levels from the four saved levels.')
            lines = mix.get('lines')
            if not isinstance(lines, list) or not 1 <= len(lines) <= 1000:
                raise serializers.ValidationError('Enter between 1 and 1,000 materials per product.')
            line_ids = set()
            for line in lines:
                if not isinstance(line, dict) or not isinstance(line.get('id'), str) or not line['id'].strip() or line['id'] in line_ids:
                    raise serializers.ValidationError('Material row IDs must be unique and nonempty.')
                line_ids.add(line['id'])
                if not isinstance(line.get('item'), str) or not line['item'].strip():
                    raise serializers.ValidationError('Enter a material name.')
                for field in ('kg', 'actualKg'):
                    value = line.get(field)
                    if field == 'actualKg' and value is None:
                        continue
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
                        raise serializers.ValidationError('Enter nonnegative kg values.')
            if any(not math.isfinite(sum(line.get(field) or 0 for line in lines)) for field in ('kg', 'actualKg')):
                raise serializers.ValidationError('Mixing total exceeds the calculation limit.')
    if key in {'import-price-settings', 'import-prices'}:
        import math
        def number(row, field, positive=False):
            value = row.get(field)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (positive and value == 0):
                raise serializers.ValidationError(f'Enter a valid {field}.')
        def import_inputs(settings):
            if not isinstance(settings, dict):
                raise serializers.ValidationError('Enter valid import settings.')
            for field in ('exchangeRate', 'bagWeight', 'transportWeightKg'):
                number(settings, field, positive=True)
            for field in ('exciseUsdPerMT', 'transportUsd', 'offloadingUgxPerBag'):
                number(settings, field)
            for field in ('iflPercent', 'ledtUgxPerKg', 'vatPercent'):
                if settings.get(field) is not None:
                    number(settings, field)
            if settings.get('bagPriceBasis') not in ('landed', 'cfr'):
                raise serializers.ValidationError('Select a bag price basis.')
        if key == 'import-price-settings':
            import_inputs(content)
            stored = SharedEntry.objects.filter(pk='import-prices').first()
            if previous != content and stored and any('settings' not in row for row in stored.content):
                raise serializers.ValidationError('Legacy import prices use these saved settings. Enter settings on individual rows.')
        else:
            ids = set()
            for row in content:
                if not isinstance(row.get('id'), str) or not row['id'].strip() or row['id'] in ids:
                    raise serializers.ValidationError('Import item IDs must be unique and nonempty.')
                ids.add(row['id'])
                if not isinstance(row.get('description'), str) or not row['description'].strip():
                    raise serializers.ValidationError('Enter an item description.')
                number(row, 'quantityMT', positive=True)
                number(row, 'usdPerMT')
                if 'settings' in row:
                    import_inputs(row['settings'])
    if key == 'rm-price-settings':
        import math
        stored = SharedEntry.objects.filter(pk='rm-prices').first()
        if previous != content and stored and any('bagWeight' not in row for row in stored.content):
            raise serializers.ValidationError('Legacy local prices use this saved bag weight. Enter the weight on individual rows.')
        value = content.get('bagWeight')
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise serializers.ValidationError('Enter a bag weight greater than zero.')
    if key == 'rm-prices':
        import math
        ids = set()
        for row in content:
            if not isinstance(row.get('id'), str) or not row['id'].strip() or row['id'] in ids:
                raise serializers.ValidationError('RM price IDs must be unique and nonempty.')
            ids.add(row['id'])
            if not isinstance(row.get('label'), str) or not row['label'].strip():
                raise serializers.ValidationError('Enter a raw material label.')
            for field in ('bagPrice', 'bagWeight') if 'bagWeight' in row else ('bagPrice',):
                value = row.get(field)
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or (field == 'bagWeight' and value == 0):
                    raise serializers.ValidationError('Enter a nonnegative bag price and a positive bag weight.')
            for field in ('vatPercent', 'ledtUgxPerKg'):
                value = row.get(field)
                if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
                    raise serializers.ValidationError(f'Enter a nonnegative {field} or leave it blank.')

    if key == 'work-in-progress':
        from .models import FinishedStockItem
        from .operational_records import dated, quantity, require, rows
        entries = rows(content)
        old_entries = rows(previous or [])
        require(set(old_entries) <= set(entries), 'Retain existing work in progress records.')
        for entry in entries.values():
            old = old_entries.get(entry['id'], {})
            if 'quotationSource' in old:
                require(entry.get('quotationSource') == old['quotationSource'], 'Retain the source quotation reference.')
            transfers = old.get('transfers', [])
            require(entry.get('transfers', []) == transfers, 'Use the WIP transfer action to post completed stock.')
            require(entry.get('approvalStatus', 'Draft') == old.get('approvalStatus', 'Draft')
                    and entry.get('approvalHistory', []) == old.get('approvalHistory', []),
                    'Use the WIP review action to change approval status.')
            if transfers:
                require(all(entry.get(field) == old.get(field) for field in ('finishedProductId', 'unit', 'quantity')),
                        'The product, unit and batch quantity are locked after a transfer.')
            require(all(isinstance(entry.get(field), str) and 0 < len(entry[field].strip()) <= 200
                        for field in ('id', 'code', 'stage', 'unit')), 'Enter a product code, stage and unit.')
            require(all(isinstance(entry.get(field, ''), str) and len(entry.get(field, '')) <= limit
                        for field, limit in (('size', 200), ('customer', 200), ('grade', 200), ('finish', 200),
                                             ('remarks', 2000), ('finishedProductId', 200))),
                    'Enter valid work in progress details.')
            require(entry.get('group') in ('Virgin', 'Reprocessed'), 'Select a material group.')
            dated(entry.get('date'))
            for field in ('quantity', 'cop'):
                if entry.get(field, '') != '':
                    quantity(entry[field])
            product = entry.get('finishedProductId')
            require(not product or FinishedStockItem.objects.filter(pk=product).exists(),
                    'Select an existing Finished Goods variant.')
    if key == 'master-departments':
        from .machine_departments import validate_departments
        validate_departments(content, previous)
    if key == 'labour-job-options':
        from .labour_jobs import validate_options
        validate_options(content, previous)
    if key == 'inhouse-waste-items':
        from .inhouse_waste import validate_items
        validate_items(content, previous)
    if key in {'inhouse-waste-entries', 'inhouse-waste-rates'}:
        from .inhouse_waste import validate_entries, validate_rates
        (validate_entries if key == 'inhouse-waste-entries' else validate_rates)(content, previous)
    if key == 'labour-job-entries':
        from .labour_jobs import validate_entries
        validate_entries(content, previous)
    if key == 'recycled-material-entries':
        from .recycled_materials import validate_entries
        validate_entries(content, previous)
    if key == 'recycled-material-rates':
        from .recycled_materials import validate_rates
        validate_rates(content, previous)
    if key == 'recycled-material-catalog':
        from .recycled_materials import validate_catalog
        validate_catalog(content, previous)
    if key == 'recycling-purchases':
        from .recycling_purchases import validate_purchases
        validate_purchases(content, previous, user)
    if key == 'recycling-materials':
        from .recycling_purchases import validate_materials
        validate_materials(content, previous)
    if key == 'quality-state':
        if set(content) != {'inspections', 'releases', 'nonConformances'} or any(not isinstance(rows, list) for rows in content.values()):
            raise serializers.ValidationError('Invalid quality record structure.')
        for rows in content.values():
            if len(rows) > 10000 or any(not isinstance(row, dict) or not isinstance(row.get('id'), str) for row in rows):
                raise serializers.ValidationError('Quality lists require identified records (maximum 10,000).')
            if len({row['id'] for row in rows}) != len(rows):
                raise serializers.ValidationError('Quality record IDs must be unique.')
        from .operational_records import validate_quality
        validate_quality(content, previous, user)
    if key == 'costing-estimates':
        from .operational_records import validate_costing
        validate_costing(content, previous, user)
    if key == 'inventory-ledger':
        from .operational_records import validate_ledger
        validate_ledger(content, previous, user)
    if key == 'invoices':
        from .operational_records import validate_invoices
        validate_invoices(content, previous, user)
    if key == 'job-tracking':
        from .operational_records import validate_tracking
        validate_tracking(content, previous, user)
    if key == 'order-links':
        from .operational_records import validate_order_links
        validate_order_links(content, previous, user)
    if key == 'exchange-rates':
        from datetime import date
        import math
        for row in content:
            try:
                if date.fromisoformat(row['date']).isoformat() != row['date']:
                    raise ValueError()
                rate = row['rate']
                if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or rate <= 0 or rate > 1e12:
                    raise ValueError()
                if row['currency'] not in {'USD', 'NGN', 'GHS', 'ZAR'} or not isinstance(row['id'], str) or not row['id']:
                    raise ValueError()
                if row.get('targetCurrency', 'UGX') != 'UGX':
                    raise ValueError()
            except (KeyError, ValueError, TypeError, AssertionError):
                raise serializers.ValidationError('Provide an ID, supported currency, valid date and positive exchange rate.')
        ids = [row['id'] for row in content]
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError('Exchange-rate IDs must be unique.')
        current = {row['id']: row for row in content}
        if any(current.get(row['id']) != row for row in previous or []):
            raise serializers.ValidationError('Recorded exchange rates are immutable. Append a new rate.')
        previous_rows = previous or []
        new_rows = [row for row in content if row['id'] not in {old['id'] for old in previous_rows}]
        new_day_keys = [(row['currency'], row.get('targetCurrency', 'UGX'), row['date']) for row in new_rows]
        if len(set(new_day_keys)) != len(new_day_keys):
            raise serializers.ValidationError('Save one rate per currency and date in each update.')
        for row in new_rows:
            same_day = [old for old in previous_rows if old['currency'] == row['currency']
                        and old.get('targetCurrency', 'UGX') == row.get('targetCurrency', 'UGX')
                        and old['date'] == row['date']]
            if same_day:
                correction_of = row.get('correctionOf')
                authorized = user.is_superuser or role(user) in {'admin', 'accounts'}
                if not authorized or correction_of not in {old['id'] for old in same_day}:
                    raise serializers.ValidationError('A rate is already saved for this date. Ask Accounts or an admin to append a correction.')
    if key == 'finished-cop-settings':
        from decimal import Decimal, InvalidOperation
        from .models import FinishedStockItem
        if set(content) - set(FinishedStockItem.objects.filter(pk__in=content).values_list('pk', flat=True)):
            raise serializers.ValidationError('Select an existing finished-goods variant.')
        for settings in content.values():
            try:
                if not isinstance(settings, dict) or set(settings) != {'averageWeight', 'unitPrice', 'vatApplicable', 'ledApplicable', 'marginPercent'}:
                    raise ValueError()
                for name in ('averageWeight', 'unitPrice', 'marginPercent'):
                    value = settings[name]
                    if value is None:
                        continue  # Missing COP inputs stay unknown while item details can still be edited.
                    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                        raise ValueError()
                    number = Decimal(str(value))
                    if not number.is_finite() or number < 0 or number > Decimal('1e12') or (name == 'averageWeight' and number == 0) or (name == 'marginPercent' and number > 100):
                        raise ValueError()
                if any(not isinstance(settings[name], bool) for name in ('vatApplicable', 'ledApplicable')):
                    raise ValueError()
            except (ValueError, InvalidOperation, TypeError, KeyError):
                raise serializers.ValidationError('Provide positive weight, non-negative price, margin from 0 to 100, and VAT/LED checkboxes.')
    if key == 'quotation-workspace':
        if any(not isinstance(row.get('id'), str) or not isinstance(row.get('lines'), list) or not isinstance(row.get('events'), list) or not isinstance(row.get('responses'), list) for row in content):
            raise serializers.ValidationError('Quotation editor records require IDs, lines, events and responses.')
        if len({row['id'] for row in content}) != len(content):
            raise serializers.ValidationError('Quotation editor IDs must be unique.')


def entry_data(entry):
    return {'key': entry.key.split(':')[0], 'content': entry.content, 'version': entry.version,
            'updatedAt': entry.updated_at.isoformat(), 'updatedBy': str(entry.updated_by_id)}


class SharedEntries(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        keys = [key for key, (read, _, _) in SCOPES.items()
                if (key == 'exchange-rates' and can_set_daily_exchange_rate(request.user)) or permitted(request.user, read)]
        stored_keys = [f'{key}:{request.user.pk}' if key == 'quotation-workspace' else key for key in keys]
        return Response({'entries': [entry_data(row) for row in SharedEntry.objects.filter(key__in=stored_keys)],
                         'readable': keys, 'writable': [key for key in keys if
                             (key == 'exchange-rates' and can_set_daily_exchange_rate(request.user))
                             or permitted(request.user, SCOPES[key][1], 'change_sharedentry')]})


class SharedEntryDetail(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def put(self, request, key):
        if key not in SCOPES or not (key == 'exchange-rates' and can_set_daily_exchange_rate(request.user)) and not permitted(request.user, SCOPES[key][1], 'change_sharedentry'):
            raise PermissionDenied('Your account cannot write this shared record.')
        body = request.data
        try:
            command = UUID(str(body['commandId']))
            version = body['expectedVersion']
            if type(version) is not int or version < 0:
                raise ValueError()
            content = body['content']
        except (KeyError, ValueError, TypeError):
            raise serializers.ValidationError('Supply commandId, nonnegative expectedVersion and content.')
        if key == 'inventory-ledger':
            from .operational_records import normalize_stock_receipt_references
            content = normalize_stock_receipt_references(content, request.user)
        stored_key = f'{key}:{request.user.pk}' if key == 'quotation-workspace' else key
        try:
            with transaction.atomic():
                entry = SharedEntry.objects.select_for_update().filter(pk=stored_key).first()
                previous_content = entry.content if entry else None
                if key == 'exchange-rates' and isinstance(content, list):
                    old_ids = {row.get('id') for row in previous_content or [] if isinstance(row, dict)}
                    actor_name = request.user.get_full_name() or request.user.get_username()
                    content = [{**row, 'enteredBy': actor_name} if isinstance(row, dict) and row.get('id') not in old_ids else row
                               for row in content]
                digest = canonical(content)
                receipt = EntryRevision.objects.filter(command_id=command).first()
                if receipt:
                    if receipt.entry_id != stored_key or receipt.actor_id != request.user.pk or receipt.content_hash != digest:
                        return Response({'detail': 'This command ID was already used for different data.'}, status=409)
                    return Response({'key': key, 'version': receipt.version, 'commandId': str(command)})
                if version != (entry.version if entry else 0):
                    return Response({'detail': 'Another user changed this record. Export your pending entry and reload before reapplying it.'}, status=409)
                try:
                    validate_content(key, content, entry.content if entry else None, request.user)
                except (KeyError, TypeError, ValueError, AttributeError, StopIteration, OverflowError):
                    raise serializers.ValidationError('Complete the required record fields with valid types and references.')
                next_version = version + 1
                if entry:
                    # Compare-and-swap also protects engines without row locks.
                    from django.utils import timezone
                    if not SharedEntry.objects.filter(pk=stored_key, version=version).update(content=content, version=next_version, updated_by=request.user, updated_at=timezone.now()):
                        error = APIException('Concurrent update; reload before saving.'); error.status_code = 409; raise error
                else:
                    entry = SharedEntry.objects.create(key=stored_key, content=content, version=next_version, updated_by=request.user)
                EntryRevision.objects.create(entry=entry, version=next_version, command_id=command, content=content, content_hash=digest, actor=request.user)
                if key == 'master-departments':
                    from .machine_departments import sync_machine_departments
                    sync_machine_departments(previous_content, content)
                if key in {'invoices', 'inventory-ledger'}:
                    from accounting.integration import shared_saved
                    shared_saved(key, content, previous_content, request.user)
                return Response({'key': key, 'version': next_version, 'commandId': str(command)})
        except IntegrityError:
            return Response({'detail': 'Concurrent update; retry the same command or reload.'}, status=409)


class ManagementActivity(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not permitted(request.user, MANAGEMENT, 'view_entryrevision'):
            raise PermissionDenied('Management access is required to review shared activity.')
        try:
            before = int(request.query_params.get('before', '0'))
        except ValueError:
            raise serializers.ValidationError('Invalid history cursor.')
        query = EntryRevision.objects.select_related('actor').order_by('-id')
        if before:
            query = query.filter(id__lt=before)
        if request.query_params.get('key'):
            query = query.filter(entry_id=request.query_params['key'])
        from django.db.models import Q
        for term in request.query_params.get('search', '').split():
            query = query.filter(
                Q(actor__username__icontains=term) | Q(actor__first_name__icontains=term)
                | Q(actor__last_name__icontains=term) | Q(recorded_at__icontains=term)
                | Q(entry__key__icontains=term) | Q(version__icontains=term) | Q(content__icontains=term)
            )
        rows = list(query[:51])
        return Response({'results': [{'id': row.pk, 'actor': row.actor.get_full_name() or row.actor.username,
            'actorId': str(row.actor_id), 'at': row.recorded_at.isoformat(), 'key': row.entry_id,
            'version': row.version, 'content': row.content, 'hash': row.content_hash} for row in rows[:50]],
            'nextBefore': rows[49].pk if len(rows) > 50 else None})


class SharedEntryCommands(APIView):
    """One UI operation may update stock, order links and a Job Card together."""
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        from types import SimpleNamespace
        if not isinstance(request.data, dict):
            raise serializers.ValidationError('Supply an object containing entry commands.')
        commands = request.data.get('commands')
        if not isinstance(commands, list) or not 1 <= len(commands) <= 50 or any(not isinstance(command, dict) or not isinstance(command.get('key'), str) for command in commands):
            raise serializers.ValidationError('Supply between one and 50 identified entry commands.')
        results = []
        for command in commands:
            result = SharedEntryDetail().put(SimpleNamespace(user=request.user, data=command), command['key'])
            if not 200 <= result.status_code < 300:
                transaction.set_rollback(True)
                return result
            results.append(result.data)
        return Response({'results': results})


class CostingSummary(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not permitted(request.user, SCOPES['costing-estimates'][0]):
            raise PermissionDenied('Costing view permission is required.')
        from .operational_records import shared
        entries = shared('costing-estimates', [])
        latest = {}
        for estimate in entries:
            if estimate.get('revision', 0) >= latest.get(estimate['number'], {}).get('revision', 0):
                latest[estimate['number']] = estimate
        return Response([{'id': row['id'], 'itemOrModel': row['input']['product'],
            'rawMaterialCost': row['totals']['materialCost'] + row['totals']['inkCost'], 'productionCost': row['totals']['processCost'],
            'otherCost': row['totals']['wasteCost'] + row['input']['overheads'] + row['input']['additionalCosts'],
            'currency': row['input']['currency'], 'exchangeRateUsed': 1, 'totalCostLocal': row['totals']['costOfProduction'],
            'lastUpdated': (row.get('approvedAt') or row['createdAt'])[:10]} for row in latest.values()])


class RecyclingRecords(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, kind):
        if not permitted(request.user, ALL):
            raise PermissionDenied('Inventory view permission is required.')
        if kind == 'granules':
            # No separate granules-production entry is offered by this frontend.
            # Raw-material receipts are not fabricated into production batches.
            return Response([])
        from .operational_records import quantity
        result = []
        for job in WorkflowJob.objects.all():
            for child in job.data.get('manufacturingItems', []):
                for stage in child.get('productionStages', []):
                    waste = quantity(stage.get('wasteQuantity') or 0); sent = quantity(stage.get('sentToRecycling') or 0)
                    for suffix, amount, forwarded in [('sent', sent, True), ('pending', waste - sent, False)]:
                        if amount > 0:
                            result.append({'id': f"{child['id']}-{stage['id']}-{suffix}", 'jobCardNumber': child['jobCardNumber'],
                                'stage': stage['name'], 'wasteQty': float(amount), 'unit': stage['wasteUnit'], 'wasteType': stage.get('wasteType') or 'Unspecified',
                                'sentToRecycling': forwarded, 'date': (stage.get('completedAt') or stage.get('startedAt') or job.data['createdDate'])[:10]})
        return Response(result)

from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import uuid4, uuid5, NAMESPACE_URL
from accounts.identity import get_user_model
from django.db import transaction
from django.db.models import Sum, Q
from django.utils import timezone
from rest_framework import serializers, permissions
from rest_framework.exceptions import PermissionDenied, APIException
from rest_framework.response import Response
from rest_framework.views import APIView
from inventory.models import RawMaterial, RawMovement
from .models import ProductionMachine, ProductionProcess, ProductionModelRevision, WorkflowOrder, WorkflowJob, FinishedStockItem, Customer, PurchaseOrderLine, GoodsReceivedLine, SharedEntry
from .job_costing import new_sheet, recalculate, validate_scope


def fail(message):
    raise serializers.ValidationError(message)


def allowed(user, action):
    if not user.is_active or not user.has_perm('erp.' + action):
        raise PermissionDenied('Your account does not have permission for this workflow action.')


def require_operational_authority(user, action):
    from .operational_policy import authorize
    authorize(user, action)


def number(value, positive=False):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0 or (positive and result == 0) or result > Decimal('99999999999'):
            fail('Enter valid nonnegative quantities within the supported range.')
        return result
    except (InvalidOperation, TypeError, ValueError):
        fail('Enter a valid number.')


def dated(value):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        fail('Enter a valid date.')


def validate_client_details(details):
    keys = {'costingMixId', 'costCurrency', 'costBreakdown', 'stageSettings', 'manualReference', 'itemCode', 'batchLot', 'routingRemarks', 'resinGrade',
            'additives', 'mixingRatio', 'mixingInstructions', 'sizeThickness', 'colour',
            'otherSettings', 'productionInstructions', 'preparedBy', 'preparedDate',
            'checkedBy', 'checkedDate', 'additionalNotes', 'qualityCheck', 'dispatchInstructions'}
    if not isinstance(details, dict) or set(details) - keys or any(
            not isinstance(value, str) or len(value) > 2000 for key, value in details.items() if key not in ('costBreakdown', 'stageSettings')):
        fail('Enter valid client Job Card details.')
    settings = details.get('stageSettings', {})
    if not isinstance(settings, dict) or len(settings) > 50:
        fail('Invalid department settings.')
    for stage_id, setting in settings.items():
        if (not isinstance(stage_id, str) or not stage_id or len(stage_id) > 150 or not isinstance(setting, dict)
                or set(setting) - {'sizeThickness', 'colour', 'otherSettings', 'instructions',
                                   'resinGrade', 'additives', 'mixingRatio', 'mixingInstructions',
                                   'additionalNotes', 'qualityCheck', 'inspectionInstructions'}
                or any(not isinstance(value, str) or len(value) > 2000 for value in setting.values())):
            fail('Invalid department settings.')
    if details.get('costCurrency', '') not in ('', 'UGX', 'USD'):
        fail('Select a supported costing currency.')
    breakdown = details.get('costBreakdown', {})
    if not isinstance(breakdown, dict) or set(breakdown) - {'raw', 'processing', 'packing'}:
        fail('Invalid cost breakdown.')
    for row in breakdown.values():
        if not isinstance(row, dict) or set(row) - {'material', 'labour', 'power', 'other', 'remarks'}:
            fail('Invalid cost head.')
        for key, value in row.items():
            if not isinstance(value, str) or len(value) > 2000:
                fail('Invalid cost breakdown value.')
            if key != 'remarks' and value:
                number(value)
    if any(any(row.get(key) for key in ('material', 'labour', 'power', 'other')) for row in breakdown.values()) and not details.get('costCurrency'):
        fail('Select the currency for the document cost breakdown.')
    for key in ('preparedDate', 'checkedDate'):
        if details.get(key):
            dated(details[key])
    return deepcopy(details)


def event(user, action, department, description):
    return {'id': str(uuid4()), 'timestamp': timezone.now().isoformat(), 'action': action,
            'user': user.get_full_name() or user.username, 'department': department, 'description': description}


def route(stages, require_units=True):
    if not isinstance(stages, list) or not stages or len(stages) > 50:
        fail('Configure between one and 50 model process steps.')
    result = []
    for index, original in enumerate(stages):
        if not isinstance(original, dict):
            fail('Each process step must contain its configured fields.')
        required = ('name', 'department', 'inputUnit', 'outputUnit', 'wasteUnit') if require_units else ('name', 'department')
        if not all(str(original.get(key, '')).strip() for key in required):
            fail('Complete process names, departments and units.' if require_units else 'Complete the process name and department.')
        if len(str(original['name'])) > 150:
            fail('Process names cannot exceed 150 characters.')
        stage = {key: deepcopy(original[key]) for key in ('name', 'department', 'inputUnit', 'outputUnit', 'wasteUnit', 'machine', 'machineId', 'processId', 'instructions', 'qcTemplateIds', 'assignedOperatorId', 'assignedOperatorName') if key in original}
        if 'assignedOperatorName' in stage:
            stage['assignedOperatorName'] = serializers.CharField(max_length=150, allow_blank=True).run_validation(stage['assignedOperatorName'] or '')
        if stage.get('assignedOperatorName') and not stage.get('assignedOperatorId'):
            name = stage['assignedOperatorName'].casefold()
            matches = [user for user in get_user_model().objects.filter(is_active=True)
                       if user.effective_role in ('production_operator', 'production_manager', 'admin')
                       and (user.get_full_name() or user.username).strip().casefold() == name]
            if len(matches) == 1:
                stage['assignedOperatorId'] = str(matches[0].pk)
        if stage.get('assignedOperatorId'):
            operator = get_user_model().objects.filter(pk=stage['assignedOperatorId'], is_active=True).first()
            if not operator or operator.effective_role not in ('production_operator', 'production_manager', 'admin'):
                fail('Select an active Production Operator, Production Manager or Admin.')
            stage['assignedOperatorId'] = str(operator.pk)
            stage['assignedOperatorName'] = operator.get_full_name() or operator.username
        if not require_units:
            for key in ('inputUnit', 'outputUnit', 'wasteUnit'):
                stage[key] = serializers.CharField(allow_blank=True, max_length=30).run_validation(original.get(key, ''))
        if stage.get('processId'):
            serializers.PrimaryKeyRelatedField(queryset=ProductionProcess.objects.all()).run_validation(stage['processId'])
        if stage.get('machineId'):
            machine = serializers.PrimaryKeyRelatedField(queryset=ProductionMachine.objects.all()).run_validation(stage['machineId'])
            if not machine.data.get('active', True):
                fail('Select an active saved machine.')
            supported = {str(value) for value in (machine.data.get('processIds') or [])}
            if supported and str(stage.get('processId', '')) not in supported:
                fail('This machine does not support the selected process.')
            stage['machine'] = machine.name
        stage.update(id=str(original.get('id') or uuid4()), sequence=index + 1, required=bool(original.get('required', True)), kind='production',
                     status='Pending', inputQuantity=None, outputQuantity=None, wasteQuantity=None, operator='', remarks='')
        for key in ('expectedInput', 'expectedOutput', 'expectedWasteQuantity', 'plannedWastePercent'):
            if original.get(key) is not None:
                stage[key] = float(number(original[key]))
        if stage.get('plannedWastePercent', 0) > 100:
            fail('Planned waste cannot exceed 100%.')
        result.append(stage)
    if not any(stage['required'] for stage in result):
        fail('Select at least one required process.')
    if len({stage['id'] for stage in result}) != len(result):
        fail('Each process occurrence needs its own step ID.')
    return result


def requirements(model, item):
    output = number(model.get('productionBatchQuantity', model.get('batchQuantity')), True)
    output_unit = model.get('productionBatchUnit', model.get('batchUnit'))
    if item['unit'] != output_unit:
        fail('Order unit must match the model production output unit. Configure an explicit production batch/yield; no unit conversion is assumed.')
    scale = number(item['quantity'], True) / output
    recipe = model.get('recipe', [])
    if not recipe or len(recipe) > 100 or len({row.get('materialId') for row in recipe}) != len(recipe):
        fail('Configure distinct raw-material quantities in the selected model recipe.')
    percentages = model.get('recipeMode') == 'percentages'
    if percentages and sum(number(row.get('percentage', 0)) for row in recipe) != 100:
        fail('Recipe percentages must total 100%.')
    mass = {'kg': Decimal(1), 'g': Decimal('0.001'), 'tonne': Decimal(1000), 'tonnes': Decimal(1000)}
    result = []
    for row in recipe:
        raw = RawMaterial.objects.filter(pk=row.get('materialId')).first()
        if not raw or raw.unit != row.get('unit'):
            fail('Model recipes require exact saved raw-material IDs and units.')
        quantity = number(row.get('quantity'), True) * scale if not percentages else number(model.get('batchQuantity'), True) * number(row.get('percentage')) / 100 * scale
        if percentages:
            if model.get('batchUnit') not in mass or raw.unit not in mass:
                fail('Percentage recipes require explicit mass units.')
            quantity = quantity * mass[model['batchUnit']] / mass[raw.unit]
        quantity = quantity.quantize(Decimal('0.000001'))
        number(quantity, True)
        result.append({'id': str(uuid4()), 'materialId': raw.pk, 'name': raw.name, 'unit': raw.unit, 'requiredQuantity': float(quantity), 'issuedQuantity': 0})
    return result


def validate_existing_manufacturing_item(item, *, production_for_stock=False):
    if not item.get('itemId'):
        return
    product = FinishedStockItem.objects.select_for_update().filter(pk=item['itemId']).first()
    if not product or product.unit != item.get('unit'):
        fail('Select the exact existing finished-goods variant and unit.')
    # Standalone replenishment creates additional output; it does not allocate
    # or consume the existing finished stock balance.
    if production_for_stock:
        return
    if product.opening_stock is None:
        fail('Confirm a zero stock balance before manufacturing an existing item with unrecorded stock.')
    balance = product.opening_stock
    balance += sum((line.quantity for line in PurchaseOrderLine.objects.filter(stock_item=product, stock_posted=True)), Decimal(0))
    balance += sum((line.quantity_received - line.damaged_quantity for line in GoodsReceivedLine.objects.filter(
        Q(purchase_line__stock_item=product) | Q(purchase_line__isnull=True, stock_item=product))), Decimal(0))
    from .operational_records import shared, quantity
    from .finished_stock import wip_movements
    balance += sum((quantity(row['quantity']) for row in wip_movements() if row['productId'] == product.pk), Decimal(0))
    balance += sum((quantity(row['quantity']) * (1 if row['type'] == 'IN' else -1) for row in shared('inventory-ledger', {'movements': []})['movements'] if str(row['productId']) == str(product.pk)), Decimal(0))
    if balance != 0:
        fail('Existing items can be manufactured only when available stock is zero. Use existing stock for this item.')


def allocate(order, user, source=None, request_id=None):
    existing = WorkflowJob.objects.filter(order=order).first() if order else None
    if existing:
        return existing
    # Preparation does not authorize production. Public allocation and all
    # operational approvals remain blocked until authority evidence is available.
    source = order.data if order else source
    manufacturing = [line for line in source['items'] if line['fulfillmentSource'] == 'manufacturing']
    if not manufacturing:
        fail('Stock-only Sales Orders do not need a Job Card.')
    parent_id = 'wf-job-' + str(uuid4())
    children = []
    for item in manufacturing:
        validate_existing_manufacturing_item(item, production_for_stock=order is None)
        mixing_snapshot = None
        if item.get('costingMixId') and order is None:
            from .costing_jobs import costing_job_recipe
            model, mixing_snapshot = costing_job_recipe(item)
            item['itemName'] = model['name']
            model_ref = {}
        else:
            revision = ProductionModelRevision.objects.filter(model_id=item.get('modelId'), revision=item.get('modelRevision')).first()
            if not revision:
                fail('Save a configured production model revision before allocating the Job Card.')
            model = revision.data
            model_ref = {'modelId': revision.model_id, 'modelRevision': revision.revision}
        custom_route = 'jobRouting' in item
        stages = route(item['jobRouting'] if custom_route else model.get('routing', []))
        materials = requirements(model, item)
        scale = number(item['quantity'], True) / number(model.get('productionBatchQuantity', model.get('batchQuantity')), True)
        for stage in stages:
            for key in ('expectedInput', 'expectedOutput', 'expectedWasteQuantity'):
                if key in stage and not custom_route:
                    stage[key] = float(number(stage[key]) * scale)
        due = item.get('requiredDate')
        if dated(due) < dated(source['date']):
            fail('Manufacturing items need delivery dates on or after the Sales Order date.')
        children.append({'id': 'wf-item-' + str(uuid4()), 'parentJobCardId': parent_id, 'jobCardNumber': '',
                         **({'salesOrderId': source['id'], 'salesOrderItemId': item['id'], 'salesOrderNumber': source['orderNumber']} if order else {'origin': 'production_for_stock'}),
                         **({'finishedProductId': item['itemId']} if item.get('itemId') else {}),
                         **({'wipId': item['wipId']} if item.get('wipId') else {}),
                         'customerName': source['customerName'], 'product': item['itemName'], **model_ref,
                         **({'costingMixing': mixing_snapshot} if mixing_snapshot else {}),
                         'modelName': model['name'], 'qty': item['quantity'], 'unit': item['unit'],
                         'requiredDate': due, 'createdDate': timezone.localdate().isoformat(), 'specifications': item.get('specifications', ''),
                         'productionRequirements': 'Calculated from the saved costing mix and confirmed batch output. PM review required.' if mixing_snapshot else 'Calculated from the saved model recipe and production batch output. PM review required.',
                         'status': 'PendingApproval', 'department': 'Production Manager', 'stages': [], 'productionStages': stages,
                         'requiredMaterials': materials, 'routingRevision': 1, 'persistedWorkflow': True,
                         **({'clientDetails': deepcopy(item['clientDetails'])} if item.get('clientDetails') else {}),
                         'activityHistory': [event(user, 'Job Card allocated', 'Production Manager', 'Model process steps and scaled material requirements submitted for review.')]})
        children[-1]['plannedCosting'] = new_sheet(children[-1], model, item=item, tax_rate=source.get('taxRate'))
    job = WorkflowJob.objects.create(order=order, request_id=request_id, data={})
    job_number = f'JC-W{job.pk:05d}'
    for child in children:
        child['jobCardNumber'] = job_number
        child['workflowKey'] = job.pk
    job.data = {'id': parent_id, 'jobCardNumber': job_number, 'origin': 'sales_order' if order else 'production_for_stock',
                **({'salesOrderId': source['id'], 'salesOrderNumber': source['orderNumber']} if order else {}),
                'customerName': source['customerName'], 'modelName': 'Manufacturing items',
                'qty': 0, 'status': 'PendingApproval', 'department': 'Production Manager', 'stages': [], 'manufacturingItems': children,
                'persistedWorkflow': True, 'workflowKey': job.pk, 'workflowVersion': 1, 'createdDate': timezone.localdate().isoformat(),
                'requiredDate': min(child['requiredDate'] for child in children), 'activityHistory': []}
    job.save(update_fields=['data'])
    if order:
        order.data = {**source, 'jobCardIds': [parent_id]}; order.save(update_fields=['data', 'updated_at'])
    return job


class Machines(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_productionprocess')
        from inventory.machine_views import machine_data
        from .machine_departments import saved_departments
        departments = saved_departments()
        return Response([{**machine_data(row, departments),
                          'processIds': [str(value) for value in (row.data.get('processIds') or [])]}
                         for row in ProductionMachine.objects.all()])

    @transaction.atomic
    def post(self, request):
        allowed(request.user, 'add_productionprocess')
        from .models import SharedEntry
        SharedEntry.objects.select_for_update().filter(pk='master-departments').first()
        name = serializers.CharField(max_length=150).run_validation(request.data.get('name'))
        department = serializers.CharField(max_length=150).run_validation(request.data.get('department'))
        ids = serializers.ListField(child=serializers.IntegerField(min_value=1), allow_empty=False).run_validation(request.data.get('processIds', []))
        ids = [str(value) for value in ids]
        if ProductionProcess.objects.filter(pk__in=ids).count() != len(set(ids)):
            fail('Select saved processes for this machine.')
        if ProductionMachine.objects.filter(name__iexact=name).exists():
            fail('This machine already exists.')
        data = {'name': name, 'department': department, 'type': str(request.data.get('type', 'production')),
                'active': True, 'processIds': ids}
        from .machine_departments import validate_machine_department
        if request.data.get('departmentId'):
            data['departmentId'] = request.data['departmentId']
        data.update(validate_machine_department(data))
        row = ProductionMachine.objects.create(name=name, data=data)
        return Response({'id': str(row.pk), **data}, status=201)


class Operators(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_workflowjob')
        users = get_user_model().objects.filter(is_active=True).select_related('assigned_role')
        return Response([{'id': str(user.pk), 'name': user.get_full_name() or user.username}
                         for user in users if user.effective_role in ('production_operator', 'production_manager', 'admin')])


class Processes(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_productionprocess')
        return Response([{**row.data, 'id': str(row.pk), 'name': row.name} for row in ProductionProcess.objects.all()])

    def post(self, request):
        allowed(request.user, 'add_productionprocess')
        stage = route([request.data], require_units=False)[0]
        for key in ('processId', 'machineId', 'machine', 'assignedOperatorId', 'assignedOperatorName'):
            stage.pop(key, None)
        if ProductionProcess.objects.filter(name__iexact=stage['name']).exists():
            fail('This process already exists. Select it from the process list.')
        row = ProductionProcess.objects.create(name=stage['name'], data=stage)
        return Response({**stage, 'id': str(row.pk)}, status=201)


class ProcessDetail(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def patch(self, request, process_id):
        allowed(request.user, 'change_productionprocess')
        from django.shortcuts import get_object_or_404
        row = get_object_or_404(ProductionProcess.objects.select_for_update(), pk=process_id)
        # Existing machine links retain the process ID; production snapshots stay unchanged.
        original = {**row.data, **request.data, 'id': str(row.pk)}
        stage = route([original], require_units=False)[0]
        for key in ('processId', 'machineId', 'machine', 'assignedOperatorId', 'assignedOperatorName'):
            stage.pop(key, None)
        if ProductionProcess.objects.filter(name__iexact=stage['name']).exclude(pk=row.pk).exists():
            fail('A process with this name already exists.')
        row.name = stage['name']
        row.data = stage
        row.save(update_fields=['name', 'data', 'updated_at'])
        return Response({**stage, 'id': str(row.pk)})


class Models(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_productionmodelrevision')
        return Response(list(ProductionModelRevision.objects.values_list('data', flat=True)))

    @transaction.atomic
    def post(self, request):
        allowed(request.user, 'add_productionmodelrevision')
        data = deepcopy(request.data)
        if not all(str(data.get(key, '')).strip() for key in ('id', 'name', 'defaultUnit')):
            fail('Model ID, name and output unit are required.')
        # Serialize revisions for the same model while preserving all historical snapshots.
        previous = ProductionModelRevision.objects.select_for_update().filter(model_id=data['id']).order_by('-revision').first()
        serializers.CharField(max_length=100).run_validation(data['id'])
        revision = serializers.IntegerField(min_value=0, max_value=1000000).run_validation(data.get('revision', 0))
        if previous and revision != previous.revision:
            fail('A newer model revision exists. Reload models before saving.')
        if data.get('routing'):
            data['routing'] = route(data['routing'])
        data['revision'] = (previous.revision if previous else revision) + 1
        data['savedBy'] = request.user.pk
        data['savedAt'] = timezone.now().isoformat()
        data['stages'] = [row['name'] for row in data.get('routing', [])]
        row = ProductionModelRevision.objects.create(model_id=data['id'], revision=data['revision'], data=data)
        return Response(row.data, status=201)


class OrderOptions(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_workfloworder')
        latest = {}
        for row in ProductionModelRevision.objects.order_by('model_id', '-revision'):
            latest.setdefault(row.model_id, row.data)
        mixing = SharedEntry.objects.filter(key='costing-mixing').first()
        return Response({'costingProducts': [{'mix': row, 'version': mixing.version} for row in mixing.content] if mixing else [],
                         'customers': [{'id': f'db:{row.pk}', 'name': row.name} for row in Customer.objects.filter(is_active=True).order_by('name')],
                         'staff': [{'id': str(row.pk), 'name': row.get_full_name() or row.username, 'detail': row.department}
                                   for row in get_user_model().objects.filter(is_active=True).order_by('username')],
                         'models': list(latest.values())})


def validated_order_total(data):
    if not all(str(data.get(key, '')).strip() for key in ('customerName', 'marketingPersonName', 'currency')) or data.get('customerType') not in ('B2B', 'B2C'):
        fail('Complete customer, marketing person, customer type and currency.')
    dated(data.get('date'))
    tax = number(data.get('taxRate'))
    if 'vatEnabled' in data and not isinstance(data['vatEnabled'], bool):
        fail('VAT selection must be true or false.')
    if data.get('vatEnabled') is False:
        tax = Decimal(0)
    if tax > 100:
        fail('Tax cannot exceed 100%.')
    items = data.get('items', [])
    if not isinstance(items, list) or not items or len(items) > 100 or len({item.get('id') for item in items}) != len(items):
        fail('Add distinct order items.')
    total = Decimal(0)
    money = lambda value: Decimal(value).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    for item in items:
        if 'vatApplicable' in item and not isinstance(item['vatApplicable'], bool):
            fail('VAT selection must be true or false for each item.')
        if not item.get('id') or not item.get('itemName') or not item.get('unit') or item.get('fulfillmentSource') not in ('stock', 'manufacturing'):
            fail('Select each item and its stock or manufacturing fulfillment source.')
        total += money(number(item.get('quantity'), True) * number(item.get('unitPrice')))
        if item['fulfillmentSource'] == 'stock' and not FinishedStockItem.objects.filter(pk=item.get('itemId'), unit=item['unit']).exists():
            fail('Stock items must reference the exact saved finished-goods variant and unit.')
        if item['fulfillmentSource'] == 'manufacturing':
            model = ProductionModelRevision.objects.filter(model_id=item.get('modelId'), revision=item.get('modelRevision')).first()
            if not model:
                fail('Select a saved, configured production model revision.')
            route(item['jobRouting'] if 'jobRouting' in item else model.data.get('routing', []))
            requirements(model.data, item)
            if dated(item.get('requiredDate')) < dated(data['date']):
                fail('Enter a manufacturing delivery date on or after the order date.')
    pricing = data.get('commercialPricing') or {}
    discount = money(number(pricing.get('discount', 0)))
    if discount > total or pricing.get('taxMode', 'exclusive') not in ('exclusive', 'inclusive'):
        fail('Check discount and tax treatment.')
    from .operational_records import commercial_totals
    return float(commercial_totals(items, discount, tax, pricing.get('taxMode', 'exclusive'))[2])


class Orders(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_workfloworder')
        return Response(list(WorkflowOrder.objects.values_list('data', flat=True)))

    @transaction.atomic
    def post(self, request):
        allowed(request.user, 'add_workfloworder')
        data = deepcopy(request.data)
        key = serializers.UUIDField().run_validation(data.pop('creationKey', None))
        if data.get('quotationId'):
            key = uuid5(NAMESPACE_URL, 'navapack-sales-quotation:' + str(data['quotationId']))
        existing = WorkflowOrder.objects.filter(request_id=key).first()
        if existing:
            # Compare original immutable entry rather than server-assigned state.
            if existing.data.get('entryRequest') != data:
                error = APIException('This Sales Order request was already saved with different details.'); error.status_code = 409; raise error
            return Response(existing.data)
        original = deepcopy(data)
        if not data.get('quotationId'):
            customer_key = str(data.get('customerId', '')).removeprefix('db:')
            customer = Customer.objects.filter(pk=customer_key, is_active=True).first() if customer_key.isdigit() else None
            if not customer:
                fail('Select an active saved customer before creating a Sales Order.')
            data['customerName'] = customer.name
        if data.get('quotationId'):
            from .order_source import quotation_source
            quotation_source(data, request.user)
            existing = WorkflowOrder.objects.filter(request_id=key).first()
            if existing:
                if existing.data.get('entryRequest') != original:
                    error = APIException('This Sales Order request was already saved with different details.'); error.status_code = 409; raise error
                return Response(existing.data)
        order_total = validated_order_total(data)
        for item in data['items']:
            if item['fulfillmentSource'] == 'manufacturing':
                validate_existing_manufacturing_item(item)
        order = WorkflowOrder.objects.create(request_id=key, data={}, created_by=request.user)
        stored = {key: deepcopy(data[key]) for key in ('customerName', 'customerId', 'date', 'marketingPersonName', 'customerType', 'requisitionOrder', 'items', 'currency', 'taxRate', 'vatEnabled', 'commercialPricing', 'quotationId', 'quotationRevisionId', 'quotationNumber', 'quotationRevision', 'prospectId', 'customerContact', 'commercialTerms') if key in data}
        stored.update(id='wf-order-' + str(order.pk), orderNumber=f'SO-W{order.pk:05d}', status='Draft', jobCardIds=[],
                      orderTotal=order_total, entryRequest=original,
                      createdBy=request.user.pk, persistedWorkflow=True)
        order.data = stored; order.save(update_fields=['data'])
        if any(item['fulfillmentSource'] == 'manufacturing' for item in data['items']):
            allocate(order, request.user)

        return Response(order.data, status=201)


class ApproveOrder(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk):
        require_operational_authority(request.user, 'order-approve')
        allowed(request.user, 'approve_workfloworder')
        if request.user.effective_role not in ('admin', 'project_manager', 'production_manager'):
            raise PermissionDenied('Project Manager, Production Manager or Admin must approve Sales Orders.')
        order = serializers.PrimaryKeyRelatedField(queryset=WorkflowOrder.objects.select_for_update()).run_validation(pk)
        if order.data.get('salesOrderApproval'):
            return Response(order.data)
        if order.data.get('status') in ('Cancelled', 'Completed', 'Dispatched'):
            fail('Closed Sales Orders cannot be approved.')
        for item in order.data['items']:
            if item['fulfillmentSource'] == 'manufacturing':
                validate_existing_manufacturing_item(item)
        order.data.update(status='Approved', salesOrderApproval={'approvedBy': request.user.get_full_name() or request.user.username,
                          'approvedById': request.user.pk, 'approvedAt': timezone.now().isoformat()})
        order.save(update_fields=['data', 'updated_at'])
        if any(item['fulfillmentSource'] == 'manufacturing' for item in order.data['items']):
            allocate(order, request.user)
        return Response(order.data)


class Allocate(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk):
        require_operational_authority(request.user, 'job-create')
        allowed(request.user, 'add_workfloworder')
        order = serializers.PrimaryKeyRelatedField(queryset=WorkflowOrder.objects.select_for_update()).run_validation(pk)
        if not order.data.get('salesOrderApproval'):
            fail('Production Manager or Admin must approve the Sales Order before Job Card allocation.')
        return Response(allocate(order, request.user).data)


class Jobs(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        allowed(request.user, 'view_workflowjob')
        return Response(list(WorkflowJob.objects.values_list('data', flat=True)))

    @transaction.atomic
    def post(self, request):
        require_operational_authority(request.user, 'job-create')
        allowed(request.user, 'add_workfloworder')
        key = serializers.UUIDField().run_validation(request.data.get('creationKey'))
        # Lock the creator to serialize duplicate submissions, including custom products.
        get_user_model().objects.select_for_update().get(pk=request.user.pk)
        fields = ('itemName', 'itemId', 'quantity', 'unit', 'modelId', 'modelRevision', 'requiredDate', 'specifications', 'jobRouting', 'carryProduction', 'costingMixId', 'costingMixVersion', 'costingMixEdits', 'mixingBatchKg', 'mixingBasis', 'mixingOutputKG', 'mixingMaterials', 'clientDetails', 'customerName')
        data = {field: deepcopy(request.data[field]) for field in fields if field in request.data}
        existing = WorkflowJob.objects.filter(request_id=key).first()
        if existing:
            if existing.data.get('manualRequest') != data:
                error = APIException('This creation key was already used with different Job Card details.'); error.status_code = 409; raise error
            return Response(existing.data)
        data['itemName'] = serializers.CharField(max_length=250).run_validation(data.get('itemName'))
        if data.pop('carryProduction', False) is True:
            stages = data.get('jobRouting')
            if not isinstance(stages, list) or len(stages) > 50 or any(not isinstance(stage, dict) for stage in stages):
                fail('Enter valid production steps.')
            for index, stage in enumerate(stages):
                if index:
                    previous = stages[index - 1]
                    stage.pop('expectedOutput', None)
                    if previous.get('expectedOutput') is not None and previous.get('expectedWasteQuantity') is not None:
                        units = [str(value or '').casefold() for value in
                                 (previous.get('outputUnit'), previous.get('wasteUnit'), stage.get('outputUnit'))]
                        if not units[0] or len(set(units)) != 1:
                            fail('Use matching output and waste units to carry production to the next step.')
                        stage['expectedOutput'] = float(round(
                            number(previous['expectedOutput']) - number(previous['expectedWasteQuantity']), 6))
                if stage.get('expectedOutput') is not None and stage.get('expectedWasteQuantity') is not None:
                    if number(stage['expectedWasteQuantity']) > number(stage['expectedOutput']):
                        fail(f'Step {index + 1} waste cannot exceed its production quantity.')

        if 'clientDetails' in data:
            data['clientDetails'] = validate_client_details(data['clientDetails'])
            if any(data['clientDetails'].get(key) for key in ('costCurrency', 'costBreakdown')) and request.user.effective_role not in ('admin', 'accounts', 'receptionist', 'production_manager'):
                raise PermissionDenied('Your role cannot enter Job Card costing.')
            if set(data['clientDetails'].get('stageSettings', {})) - {str(s.get('id')) for s in data.get('jobRouting', [])}:
                fail('Department settings must reference a saved routing step.')
        customer = serializers.CharField(max_length=250, allow_blank=True).run_validation(data.get('customerName', ''))
        if 'costingMixEdits' in data:
            from .costing_jobs import update_job_mix
            update_job_mix(data, request.user, key)
            for field in ('costingMixEdits', 'mixingBasis', 'mixingOutputKG', 'mixingMaterials'):
                data.pop(field, None)
        if data.get('costingMixId') and 'mixingBasis' not in data:
            from .costing_jobs import actual_mix_batch
            data.update(actual_mix_batch(data))
            if 'mixingBatchKg' in data:
                data['quantity'] = float(number(data.pop('mixingBatchKg'), True))
        data['unit'] = serializers.CharField(max_length=30).run_validation(data.get('unit'))
        number(data.get('quantity'), True)
        data.update(id=str(uuid4()), fulfillmentSource='manufacturing')
        source = {'date': timezone.localdate().isoformat(), 'customerName': customer, 'items': [data]}
        job = allocate(None, request.user, source, key)
        job.data['manualRequest'] = {field: deepcopy(request.data[field]) for field in fields if field in request.data}
        job.save(update_fields=['data'])
        return Response(job.data, status=201)


class JobAction(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk, action):
        permission = {'approve': 'approve_workflowjob', 'edit': 'change_workflowjob', 'issue': 'issue_workflowjob', 'costing': 'view_workflowjob', 'approve-costing': 'approve_workflowjob', 'step-record': 'view_workflowjob'}.get(action)
        if not permission:
            fail('Unknown workflow action.')
        allowed(request.user, permission)
        if action == 'costing' and request.user.effective_role not in ('admin', 'accounts', 'receptionist', 'production_manager'):
            raise PermissionDenied('Sales, Accounts or Production Manager must prepare costing.')
        job = serializers.PrimaryKeyRelatedField(queryset=WorkflowJob.objects.select_for_update()).run_validation(pk)
        if action in ('approve', 'issue') and job.order_id and not job.order.data.get('salesOrderApproval'):
            fail('Approve the linked Sales Order before approving or issuing its Job Card.')
        if job.source_confirmed_revision_id is not None or job.control_revisions.exists():
            error = APIException('Controlled Job Cards require controlled commands; approval and issue policy are not configured.')
            error.status_code = 409
            raise error
        if action in ('approve', 'issue', 'approve-costing'):
            require_operational_authority(request.user, {'approve': 'job-approve', 'issue': 'job-issue', 'approve-costing': 'costing-approve'}[action])
        if request.data.get('expectedVersion') != job.version:
            error = APIException('This Job Card changed in another session. Reload before continuing.'); error.status_code = 409; raise error
        card = deepcopy(job.data)
        item_id = request.data.get('itemId')
        if action == 'approve':
            if any(child.get('approval') or child['status'] != 'PendingApproval' for child in card['manufacturingItems']):
                fail('Only unapproved pending Job Cards can be approved.')
            for child in card['manufacturingItems']:
                if child.get('plannedCosting') and child['plannedCosting']['status'] != 'Approved':
                    fail('Complete and approve each planned costing sheet before approving the Job Card.')
                route(child['productionStages'])
                child.update(status='StoreIssuePending', department='Store', approval={'approvedBy': request.user.get_full_name() or request.user.username, 'approvedAt': timezone.now().isoformat()})
                child['routingApproved'] = {'revision': child['routingRevision'], 'stages': deepcopy(child['productionStages']), 'materials': deepcopy(child['requiredMaterials']), **child['approval']}
                child['activityHistory'].append(event(request.user, 'Approved', 'Store', 'Approved by Production Manager and forwarded for Store Issue.'))
        else:
            child = next((row for row in card['manufacturingItems'] if row['id'] == item_id), None)
            if not child:
                fail('Select the manufacturing item within this Job Card.')
            if action == 'step-record':
                stage = next((row for row in child['productionStages'] if
                              row['id'] == request.data.get('stageId') and row['required']), None)
                if not stage:
                    fail('Select a required production step.')
                actor = request.user
                manager = actor.is_superuser or actor.effective_role in ('admin', 'production_manager')
                assigned = actor.effective_role == 'production_operator' and str(actor.pk) == str(stage.get('assignedOperatorId'))
                if not (manager or assigned or actor.effective_role == 'receptionist'):
                    raise PermissionDenied('This step is available to its assigned operator, entry clerk and production managers.')
                command = serializers.ChoiceField(choices=['save', 'check', 'approve']).run_validation(request.data.get('command'))
                records = child.setdefault('stepRecords', {})
                record = records.setdefault(stage['id'], {})
                stamp = {'by': actor.get_full_name() or actor.username, 'at': timezone.now().isoformat()}
                if record.get('approved'):
                    fail('This department record has already been approved.')
                if command == 'save':
                    values = request.data.get('record')
                    fields = {'handledBy', 'notes', 'qualityResult', 'inspectionResult'}
                    if not isinstance(values, dict) or set(values) - fields:
                        fail('Enter valid department record details.')
                    for key, value in values.items():
                        record[key] = serializers.CharField(max_length=2000, allow_blank=True).run_validation(value)
                    record['saved'] = stamp
                    record.pop('checked', None)
                else:
                    if not manager:
                        raise PermissionDenied('A Production Manager must verify department records.')
                    if stage['status'] != 'Completed' or not record.get('saved'):
                        fail('Complete the production step and save its returned job sheet first.')
                    if command == 'approve' and not record.get('checked'):
                        fail('Check the department record before approving it.')
                    record['checked' if command == 'check' else 'approved'] = stamp
                child['activityHistory'].append(event(actor, 'Department record ' + command, stage['department'], stage['name']))
                job.version += 1
                card['workflowVersion'] = job.version
                job.data = card
                job.save(update_fields=['data', 'version', 'updated_at'])
                return Response(card)

            if action in ('costing', 'approve-costing'):
                if (child.get('approval') or child['status'] != 'PendingApproval') and not (child.get('quotationAutoApproved') and child['status'] in ('Approved', 'StoreIssuePending')):
                    fail('Approved or issued Job Card costing is locked.')
                previous = child.get('plannedCosting')
                if request.data.get('expectedCostingRevision', (previous or {}).get('revision', 0)) != (previous or {}).get('revision', 0):
                    error = APIException('This costing sheet changed while you were editing. Reload and review the latest revision.'); error.status_code = 409; raise error
                from .costing_jobs import job_model_data
                sheet = new_sheet(child, job_model_data(child), previous) if action == 'costing' else deepcopy(previous)
                if not sheet:
                    fail('Create and complete the planned costing sheet first.')
                if action == 'costing':
                    if 'input' in request.data:
                        if not isinstance(request.data['input'], dict):
                            fail('Costing inputs must contain the saved material and process scope.')
                        sheet['input'] = deepcopy(request.data['input'])
                    validate_scope(sheet['input'], child)
                    sheet = recalculate(sheet, child)
                else:
                    sheet = recalculate(sheet, child)
                    if sheet['totals'] is None:
                        fail('Complete planned costing before PM approval: ' + sheet['validationError'])
                    sheet.update(status='Approved', approvedBy=request.user.get_full_name() or request.user.username, approvedAt=timezone.now().isoformat())
                child['plannedCosting'] = sheet
                child['activityHistory'].append(event(request.user, 'Planned costing ' + ('approved' if action == 'approve-costing' else 'saved'), 'Production Manager', f"Costing revision {sheet['revision']}; actual waste is recorded during production."))
            elif action == 'edit':
                if (child.get('approval') or child['status'] != 'PendingApproval') and not (child.get('quotationAutoApproved') and child['status'] in ('Approved', 'StoreIssuePending')):
                    fail('Approved or issued requirements are locked.')
                change = request.data.get('change', {})
                if ('qty' in change and number(change['qty'], True) != number(child['qty'])) or ('unit' in change and change['unit'] != child['unit']):
                    fail('Job quantity and unit must match the Sales Order. Order amendments require separate review.')
                for key in ('specifications', 'productionRequirements', 'requiredDate'):
                    if key in change:
                        child[key] = change[key]
                if 'clientDetails' in change:
                    details = validate_client_details(change['clientDetails'])
                    mix_id = details.get('costingMixId')
                    if mix_id:
                        mixing = SharedEntry.objects.filter(key='costing-mixing').first()
                        if not mixing or not any(row.get('id') == mix_id for row in mixing.content):
                            fail('Select a saved Costing product mix.')
                        bound_mix = (child.get('costingMixing') or {}).get('mix', {}).get('id')
                        if bound_mix and bound_mix != mix_id:
                            fail('The production recipe is bound to a different costing mix.')
                    stage_ids = {stage['id'] for stage in child.get('productionStages', [])}
                    if set(details.get('stageSettings', {})) - stage_ids:
                        fail('Department settings must reference a saved routing step.')
                    previous_details = child.get('clientDetails') or {}
                    if any(details.get(key) != previous_details.get(key) for key in ('costCurrency', 'costBreakdown')):
                        if request.user.effective_role not in ('admin', 'accounts', 'receptionist', 'production_manager'):
                            raise PermissionDenied('Your role cannot change Job Card costing.')
                    child['clientDetails'] = details
                if dated(child['requiredDate']) < dated(job.order.data['date'] if job.order_id else card['createdDate']):
                    fail('Required date cannot precede the order or manual Job Card creation date.')
                if 'productionStages' in change:
                    child['productionStages'] = route(change['productionStages'])
                if 'requiredMaterials' in change:
                    materials = change['requiredMaterials']
                    if not materials or len({row.get('materialId') for row in materials}) != len(materials) or len({row.get('id') for row in materials}) != len(materials):
                        fail('Use distinct, positive material requirements.')
                    for row in materials:
                        if not row.get('id') or not RawMaterial.objects.filter(pk=row.get('materialId'), unit=row.get('unit')).exists() or number(row.get('issuedQuantity', 0)) != 0:
                            fail('Select exact unissued raw materials and units.')
                        number(row.get('requiredQuantity'), True)
                    child['requiredMaterials'] = deepcopy(materials)
                child['activityHistory'].append(event(request.user, 'PM correction', 'Production Manager', 'Required materials/process steps reviewed and corrected before approval.'))
                if child.get('plannedCosting') and any(key in change for key in ('productionStages', 'requiredMaterials')):
                    from .costing_jobs import job_model_data
                    child['plannedCosting'] = new_sheet(child, job_model_data(child), child['plannedCosting'])
            else:
                if not child.get('approval') or (child['status'] not in ('StoreIssuePending', 'MaterialIssued') and not (child.get('quotationAutoApproved') and child['status'] == 'Approved')):
                    fail('Only approved items awaiting Store Issue can issue materials.')
                quantities = request.data.get('quantities', {})
                if not isinstance(quantities, dict) or set(quantities) - {row['id'] for row in child['requiredMaterials']}:
                    fail('Issue quantities must reference the approved material requirements.')
                did_issue = False
                for row in sorted(child['requiredMaterials'], key=lambda row: row['materialId']):
                    quantity = number(quantities.get(row['id'], 0))
                    if quantity != quantity.quantize(Decimal('0.000001')):
                        fail('Issue quantities support up to six decimal places.')
                    if quantity == 0:
                        continue
                    if quantity > number(row['requiredQuantity']) - number(row['issuedQuantity']):
                        fail('Issue exceeds the remaining approved requirement.')
                    raw = RawMaterial.objects.select_for_update().get(pk=row['materialId'])
                    if raw.unit != row['unit'] or raw.opening_stock is None or timezone.localdate() < raw.opening_date:
                        fail('Confirm the material opening balance, unit and date before issue.')
                    totals = {r['movement_type']: r['total'] for r in raw.movements.values('movement_type').annotate(total=Sum('quantity'))}
                    balance = raw.opening_stock + totals.get('IN', 0) - totals.get('OUT', 0)
                    from .operational_records import raw_held_quantity
                    balance -= raw_held_quantity(raw)
                    if quantity > balance:
                        fail('Required issue exceeds current Raw Material stock. Reload and issue only available quantities.')
                    RawMovement.objects.create(id='wf-issue-' + str(uuid4()), material=raw, date=timezone.localdate(), movement_type='OUT', quantity=quantity,
                                               reference=card['jobCardNumber'], remarks=f'Store issue for {child["product"]}', created_by=request.user)
                    row['issuedQuantity'] = float(number(row['issuedQuantity']) + quantity); did_issue = True
                if not did_issue:
                    fail('Enter at least one positive material issue quantity.')
                child.update(status='MaterialIssued', department='Production')
                child['activityHistory'].append(event(request.user, 'Materials issued', 'Store', 'Approved quantities issued and Raw Material OUT recorded atomically.'))
        children = card['manufacturingItems']
        card['status'] = 'PendingApproval' if any(row['status'] == 'PendingApproval' for row in children) else 'MaterialIssued' if any(row['status'] == 'MaterialIssued' for row in children) else 'Approved' if card.get('quotationAutoApproved') else 'StoreIssuePending'
        card['department'] = 'Production Manager' if card['status'] == 'PendingApproval' else 'Store' if card['status'] == 'StoreIssuePending' else 'Production'
        card['storeIssueComplete'] = all(all(number(row['issuedQuantity']) >= number(row['requiredQuantity']) for row in child['requiredMaterials']) for child in children)
        job.version += 1; card['workflowVersion'] = job.version; job.data = card
        job.save(update_fields=['data', 'version', 'updated_at'])
        return Response(card)

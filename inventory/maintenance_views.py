"""Paper maintenance sheets and their inventory postings."""
from uuid import uuid4

from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from erp.models import ProductionMachine
from erp.machine_departments import saved_departments
from .catalog_models import Consumable, SpareItem
from .catalogue_service import balance, post_movement, serialized
from .machine_views import machine_data
from .models import MaintenanceJob
from .maintenance_pdf import job_pdf


CATALOGUES = {'Spare': SpareItem, 'Consumable': Consumable}


class MaterialInput(serializers.Serializer):
    kind = serializers.ChoiceField(choices=list(CATALOGUES))
    id = serializers.UUIDField()
    quantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=0)


class IssueInput(serializers.Serializer):
    machine = serializers.IntegerField(min_value=1)
    assigned_to = serializers.CharField(max_length=150)
    work_type = serializers.ChoiceField(choices=['Preventive service', 'Repair'])
    tasks = serializers.ListField(child=serializers.CharField(max_length=500), min_length=1, max_length=100)
    materials = MaterialInput(many=True, max_length=100)


class TaskReturn(serializers.Serializer):
    done = serializers.BooleanField()
    remarks = serializers.CharField(max_length=1000)


class ReturnInput(serializers.Serializer):
    signed_by = serializers.CharField(max_length=150)
    service_date = serializers.DateField()
    tasks = TaskReturn(many=True, max_length=100)
    materials = MaterialInput(many=True, max_length=100)


class JobOutput(serializers.ModelSerializer):
    issued_on = serializers.SerializerMethodField()

    def get_issued_on(self, job):
        return timezone.localdate(job.issued_at).isoformat()

    issued_by = serializers.CharField(source='issued_by.username')
    completed_by = serializers.SlugRelatedField(slug_field='username', read_only=True)

    class Meta:
        model = MaintenanceJob
        fields = '__all__'


def require(user, verb):
    if not user.has_perm(f'inventory.{verb}_maintenancejob'):
        raise PermissionDenied('Maintenance job sheet permission required.')


def parse(schema, request):
    serializer = schema(data=request.data)
    serializer.is_valid(raise_exception=True)
    return serializer.validated_data


def material_rows(lines):
    rows = {}
    for line in lines:
        key = (line['kind'], str(line['id']))
        if key in rows:
            raise serializers.ValidationError('Enter each material once.')
        item = CATALOGUES[line['kind']].objects.filter(pk=line['id']).first()
        if not item:
            raise serializers.ValidationError('Select a saved catalogue item.')
        rows[key] = (item, line['quantity'])
    return rows


def snapshot(item, kind, planned):
    return {'id': str(item.pk), 'kind': kind, 'code': item.code, 'name': item.name,
            'unit': item.unit, 'planned': str(planned)}


class JobRegister(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        require(request.user, 'view')
        departments = saved_departments()
        materials = []
        for kind, model in CATALOGUES.items():
            can_view_cost = request.user.has_perm(f'inventory.view_{model._meta.model_name}')
            items = model.objects.filter(is_active=True).prefetch_related('movements').order_by('name', 'code')
            for item in items:
                stock = balance(item)['current_stock']
                materials.append({
                    'id': str(item.pk), 'kind': kind, 'code': item.code, 'name': item.name,
                    'unit': item.unit, 'description': item.description, 'supplier': item.supplier,
                    'department': item.department, 'storage_location': item.storage_location,
                    'expense_classification': item.expense_classification,
                    'category': item.get_category_display() if kind == 'Spare' else item.category,
                    'subcategory': getattr(item, 'subcategory', ''), 'machine': getattr(item, 'machine', ''),
                    'minimum_stock': str(item.minimum_stock),
                    'reorder_quantity': str(item.reorder_quantity) if kind == 'Consumable' else None,
                    'current_stock': str(stock) if stock is not None else None,
                    **({'unit_cost': str(item.unit_cost) if item.unit_cost is not None else None} if can_view_cost else {}),
                })
        jobs = MaintenanceJob.objects.select_related('issued_by', 'completed_by')
        return Response({
            'machines': [machine_data(m, departments) for m in ProductionMachine.objects.order_by('name')],
            'jobs': JobOutput(jobs, many=True).data, 'materials': materials,
            'today': timezone.localdate().isoformat(),
            'canIssue': request.user.has_perm('inventory.add_maintenancejob'),
            'canComplete': request.user.has_perm('inventory.change_maintenancejob'),
        })

    @serialized
    def post(self, request):
        require(request.user, 'add')
        data = parse(IssueInput, request)
        machine = get_object_or_404(ProductionMachine.objects.select_for_update(), pk=data['machine'])
        if MaintenanceJob.objects.filter(machine=machine, completed_at=None).exists():
            return Response({'detail': 'This machine already has an open sheet. Reload to open it.'}, status=409)
        materials = []
        for (kind, _), (item, quantity) in material_rows(data['materials']).items():
            if not item.is_active or not quantity:
                raise serializers.ValidationError('Plan a positive quantity of an active material.')
            materials.append(snapshot(item, kind, quantity))
        info = machine_data(machine)
        job = MaintenanceJob.objects.create(
            machine=machine, machine_snapshot={k: info.get(k, '') for k in ('name', 'type', 'department', 'departmentId')},
            assigned_to=data['assigned_to'], work_type=data['work_type'], issued_by=request.user,
            tasks=[{'work': work} for work in data['tasks']], materials=materials)
        machine.data = {**machine.data, 'active': False, 'serviceStatus': 'Under maintenance'}
        machine.save(update_fields=['data', 'updated_at'])
        return Response(JobOutput(job).data, status=201)


class CompleteJob(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @serialized
    def post(self, request, pk):
        require(request.user, 'change')
        job = get_object_or_404(MaintenanceJob.objects.select_for_update(), pk=pk)
        if job.completed_at:
            return Response({'detail': 'Sheet already completed. Reload to see the signed return.'}, status=409)
        data = parse(ReturnInput, request)
        if not timezone.localdate(job.issued_at) <= data['service_date'] <= timezone.localdate():
            raise serializers.ValidationError('Service date must be between issue and today.')
        if len(data['tasks']) != len(job.tasks) or not all(row['done'] for row in data['tasks']):
            raise serializers.ValidationError('Confirm every issued task before returning the machine to service.')
        rows = material_rows(data['materials'])
        planned = {(r['kind'], r['id']): r for r in job.materials}
        if planned.keys() - rows.keys():
            raise serializers.ValidationError('Enter actual usage for each planned material, including zero.')
        reference = f'MP-{job.pk:06d}'
        materials = []
        for key, (item, actual) in rows.items():
            kind, _ = key
            row = planned.get(key) or snapshot(item, kind, 0)
            if actual:
                # Closing a signed sheet authorizes only issues linked to this job.
                movement, _ = post_movement(item.pk, {
                    'request_id': uuid4(), 'movement_type': 'OUT', 'quantity': actual,
                    'unit': row['unit'], 'reference': reference, 'job_reference': reference,
                    'machine': job.machine_snapshot['name'], 'issued_to': data['signed_by'],
                    'department': 'Maintenance', 'purpose': 'Machine Maintenance', 'date': data['service_date'],
                }, request.user, CATALOGUES[kind])
                row['movement'] = movement.transaction_reference
            materials.append({**row, 'actual': str(actual)})
        job.materials = materials
        job.tasks = [{**task, **result} for task, result in zip(job.tasks, data['tasks'])]
        job.signed_by = data['signed_by']
        job.service_date = data['service_date']
        job.completed_by = request.user
        job.completed_at = timezone.now()
        job.save()
        machine = ProductionMachine.objects.select_for_update().get(pk=job.machine_id)
        machine.data = {**machine.data, 'active': True, 'serviceStatus': 'Working (serviced)'}
        machine.save(update_fields=['data', 'updated_at'])
        return Response(JobOutput(job).data)


class JobPDF(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        require(request.user, 'view')
        job = get_object_or_404(MaintenanceJob, pk=pk)
        return FileResponse(job_pdf(job), content_type='application/pdf', filename=f'MP-{job.pk:06d}.pdf')

    def post(self, request, pk):
        from io import BytesIO
        from PIL import Image, UnidentifiedImageError

        require(request.user, 'view')
        require(request.user, 'change')
        job = get_object_or_404(MaintenanceJob, pk=pk)
        images = {}
        for key in ('signature', 'seal'):
            upload = request.FILES.get(key)
            if not upload:
                continue
            if upload.size > 1024 * 1024:
                raise serializers.ValidationError('Print images must be 1 MB or smaller.')
            try:
                with Image.open(upload, formats=['PNG', 'JPEG']) as image:
                    if image.width > 2400 or image.height > 2400:
                        raise serializers.ValidationError('Print images must be at most 2400 pixels on either side.')
                    stream = BytesIO()
                    image.convert('RGBA').save(stream, format='PNG')
                    stream.seek(0)
                    images[key] = stream
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                raise serializers.ValidationError('Upload a valid PNG or JPEG print image.')
        return FileResponse(job_pdf(job, images), content_type='application/pdf', filename=f'MP-{job.pk:06d}.pdf')

from uuid import uuid4
from django.db import transaction
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from erp.models import EntryRevision, SharedEntry, Unit
from erp.shared_entries import canonical, validate_content
from .models import QuotationDraft

KEY = 'work-in-progress'
DETAIL_FIELDS = ('code', 'size', 'customer', 'group', 'grade', 'finish', 'unit',
                 'stage', 'date', 'remarks', 'finishedProductId')


def option(row):
    return {key: row.get(key, '') for key in ('id', 'code', 'size', 'unit', 'grade', 'finish', 'stage')}


class WipProductInput(serializers.Serializer):
    requestId = serializers.UUIDField()
    quotationId = serializers.UUIDField()
    lineId = serializers.UUIDField()
    code = serializers.CharField(max_length=200)
    unit = serializers.CharField(max_length=30)
    stage = serializers.CharField(max_length=200)
    group = serializers.ChoiceField(choices=['Virgin', 'Reprocessed'])
    date = serializers.DateField()
    size = serializers.CharField(max_length=200, allow_blank=True, default='')
    customer = serializers.CharField(max_length=200, allow_blank=True, default='')
    grade = serializers.CharField(max_length=200, allow_blank=True, default='')
    finish = serializers.CharField(max_length=200, allow_blank=True, default='')
    remarks = serializers.CharField(max_length=2000, allow_blank=True, default='')
    finishedProductId = serializers.CharField(max_length=200, allow_blank=True, default='')

    def validate_unit(self, value):
        if not Unit.objects.filter(code=value, is_active=True).exists():
            raise serializers.ValidationError('Select an active unit.')
        return value


class QuotationWipProducts(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def require_editor(self, user):
        if not user.has_perm('quotations.add_quotation'):
            raise PermissionDenied('Quotation editing permission is required.')

    def get(self, request):
        self.require_editor(request.user)
        content = SharedEntry.objects.filter(pk=KEY).values_list('content', flat=True).first() or []
        return Response([option(row) for row in content])

    @transaction.atomic
    def post(self, request):
        self.require_editor(request.user)
        serializer = WipProductInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        quotation_id = values['quotationId']
        draft = QuotationDraft.objects.select_for_update().filter(pk=quotation_id).first()
        if draft and (draft.created_by_id != request.user.pk or draft.editor_data.get('deletedAt')):
            raise PermissionDenied('This quotation cannot accept a WIP product.')
        entry, _ = SharedEntry.objects.select_for_update().get_or_create(
            key=KEY, defaults={'content': [], 'version': 0, 'updated_by': request.user})
        row_id = f"wip-{values['requestId']}"
        source = {'quotationId': str(quotation_id), 'lineId': str(values['lineId']), 'createdBy': str(request.user.pk)}
        previous = next((row for row in entry.content if row['id'] == row_id), None)
        if previous:
            if previous.get('quotationSource') != source:
                return Response({'detail': 'This creation request already belongs to another quotation line.'}, status=409)
            return Response(option(previous))

        row = {key: values[key] for key in DETAIL_FIELDS}
        row.update(id=row_id, date=values['date'].isoformat(), quantity='', cop='', quotationSource=source)
        content = [row, *entry.content]
        validate_content(KEY, content, entry.content, request.user)
        entry.content = content
        entry.version += 1
        entry.updated_by = request.user
        entry.save(update_fields=['content', 'version', 'updated_by', 'updated_at'])
        EntryRevision.objects.create(entry=entry, version=entry.version, command_id=uuid4(), content=content,
                                     content_hash=canonical(content), actor=request.user)
        return Response(option(row), status=201)

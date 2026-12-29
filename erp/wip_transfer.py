from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework import permissions, serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import EntryRevision, FinishedStockItem, SharedEntry
from .shared_entries import canonical, permitted


class TransferInput(serializers.Serializer):
    requestId = serializers.UUIDField()
    rowId = serializers.CharField(max_length=200)
    quantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'))


class WipTransfer(APIView):
    permission_classes = [permissions.IsAuthenticated]

    @transaction.atomic
    def post(self, request):
        if not permitted(request.user, {'admin'}, 'change_sharedentry'):
            raise PermissionDenied('Work in Progress edit access is required.')
        serializer = TransferInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        values = serializer.validated_data
        command = values['requestId']
        entry = SharedEntry.objects.select_for_update().filter(pk='work-in-progress').first()
        row = next((item for item in entry.content if item['id'] == values['rowId']), None) if entry else None
        if row is None:
            raise serializers.ValidationError('Save the WIP record before transferring.')
        transfers = row.get('transfers', [])
        previous = next((item for item in transfers if item['id'] == str(command)), None)
        if previous:
            if previous['actor'] != str(request.user.pk) or Decimal(previous['quantity']) != values['quantity']:
                return Response({'detail': 'This transfer request was already used.'}, status=409)
            return Response(previous)
        if EntryRevision.objects.filter(command_id=command).exists():
            return Response({'detail': 'This transfer request was already used.'}, status=409)
        product = FinishedStockItem.objects.select_for_update().filter(pk=row.get('finishedProductId')).first()
        today = timezone.localdate()
        if not product or row['unit'] != product.unit:
            raise serializers.ValidationError('Link an exact Finished Goods variant with the same unit.')
        if today < product.opening_date or today.isoformat() < row['date']:
            raise serializers.ValidationError('The transfer cannot precede the WIP or stock opening date.')
        remaining = Decimal(row.get('quantity') or '0') - sum((Decimal(t['quantity']) for t in transfers), Decimal(0))
        if values['quantity'] > remaining:
            raise serializers.ValidationError(f'Only {remaining} {product.unit} remain available to transfer.')
        movement = {'id': str(command), 'actor': str(request.user.pk), 'quantity': str(values['quantity']),
                    'productId': product.pk, 'date': today.isoformat(), 'unit': product.unit}
        row['transfers'] = [*transfers, movement]
        digest = canonical(entry.content)
        version = entry.version + 1
        if not SharedEntry.objects.filter(pk=entry.pk, version=entry.version).update(
            content=entry.content, version=version, updated_by=request.user, updated_at=timezone.now()
        ):
            return Response({'detail': 'WIP changed. Reload before retrying.'}, status=409)
        EntryRevision.objects.create(entry=entry, version=version, command_id=command, content=entry.content,
                                     content_hash=digest, actor=request.user)
        from accounting.integration import enqueue
        enqueue(f'wip-transfer:{command}', {
            'kind': 'stock-receipt', 'number': f'VAL-WIP-{command}', 'date': movement['date'],
            'item': f'finished:{product.pk}', 'unit': product.unit, 'quantity': movement['quantity'],
            'contra': '1600',
        }, request.user)
        return Response(movement, status=201)

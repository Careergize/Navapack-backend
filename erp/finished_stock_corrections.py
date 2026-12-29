"""Audited corrections for standalone finished-goods movements."""
from copy import deepcopy
from decimal import Decimal, ROUND_HALF_UP

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import permissions, serializers, status
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView

from accounting.models import Book, PostingEvent
from accounting.receipt_costs import recorded_cost

from .models import EntryRevision, FinishedStockItem, GoodsReceivedLine, PurchaseOrderLine, SharedEntry
from .operational_records import dated, quantity, require, rows, shared, validate_stock_balances
from .shared_entries import canonical, permitted

LEDGER = 'inventory-ledger'
LINK_FIELDS = (
    'dispatchId', 'salesOrderId', 'salesOrderItemId', 'purchaseOrderId', 'goodsReceivedNoteId',
    'jobCardId', 'manufacturingItemId', 'qualityReleaseId', 'stockApprovalId', 'reversalOf', 'sale',
)


class CorrectionSerializer(serializers.Serializer):
    commandId = serializers.UUIDField()
    productId = serializers.CharField(max_length=200)
    movementId = serializers.CharField(max_length=200)
    expectedQuantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'))
    expectedDate = serializers.DateField()
    date = serializers.DateField()
    expectedCorrectionId = serializers.UUIDField(allow_null=True)
    quantity = serializers.DecimalField(max_digits=20, decimal_places=6, min_value=Decimal('0.000001'))
    reason = serializers.CharField(max_length=500)


def correct_quantity(movement, corrected):
    previous = quantity(movement['quantity'], True)
    movement['quantity'] = float(corrected)
    pricing = movement.get('receiptPricing')
    if pricing and 'cartons' in pricing:
        if movement['unit'].lower() == 'ctn':
            cartons = corrected.to_integral_value()
            matches = cartons == corrected
        else:
            kg_per_carton = quantity(pricing.get('kgPerCarton'), True)
            cartons = (corrected / kg_per_carton).to_integral_value(rounding=ROUND_HALF_UP)
            matches = (cartons * kg_per_carton).quantize(Decimal('0.000001'), rounding=ROUND_HALF_UP) == corrected
        require(cartons > 0 and matches, 'Enter a quantity matching a whole number of cartons at the saved weight per carton.')
        pricing['cartons'] = int(cartons)
    snapshot = movement.get('quantitySnapshot')
    if snapshot:
        snapshot['originalQuantity'] = float(corrected)
        if snapshot.get('convertedKG') is not None:
            snapshot['convertedKG'] = float(quantity(snapshot['convertedKG']) * corrected / previous)


class FinishedStockCorrection(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        if not permitted(request.user, {'accounts', 'admin'}):
            raise PermissionDenied('Only Accounting or Admin may review stock corrections.')
        product = request.query_params.get('productId')
        if not product or not FinishedStockItem.objects.filter(pk=product).exists():
            raise NotFound('Select an existing Finished Goods product.')
        ledger = shared(LEDGER, {'movements': []})
        sources = [
            (row['id'], f"finished-movement:{row['id']}" if not row.get('dispatchId') else
             f"{'dispatch-return' if row.get('reversalOf') else 'dispatch'}:{row['dispatchId']}")
            for row in ledger['movements'] if row['productId'] == product
        ]
        sources.extend((f'purchase-line-{line_id}', f'purchase-receipt:{order_id}:{line_id}')
                       for line_id, order_id in PurchaseOrderLine.objects.filter(
                           stock_item_id=product, stock_posted=True).values_list('pk', 'order_id'))
        sources.extend((f'grn-line-{line_id}', f'grn:{note_id}:{line_id}')
                       for line_id, note_id in GoodsReceivedLine.objects.filter(
                           Q(purchase_line__stock_item_id=product) | Q(purchase_line__isnull=True, stock_item_id=product)).values_list('pk', 'note_id'))
        postings = PostingEvent.all_objects.filter(company_id=1, pk__in={source for _, source in sources}).in_bulk()
        results = {}
        for movement_id, source in sources:
            event = postings.get(source)
            results[movement_id] = ('Not queued' if event is None else 'Cancelled' if event.cancelled else
                                    'Posted' if event.document_id else 'Pending posting')
        return Response({'statuses': results})

    def post(self, request):
        if not permitted(request.user, {'accounts', 'admin'}):
            raise PermissionDenied('Only Accounting or Admin may correct finished-goods quantities.')
        serializer = CorrectionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        command = data['commandId']
        expected_id = str(data['expectedCorrectionId']) if data['expectedCorrectionId'] else None
        conflict = {'detail': 'This movement changed while you were editing. Reload the report and try again.'}
        try:
            with transaction.atomic():
                entry = SharedEntry.objects.select_for_update().filter(pk=LEDGER).first()
                if not entry:
                    raise NotFound('This movement belongs to a source document or is no longer available.')
                prior_revision = EntryRevision.objects.filter(command_id=command).first()
                if prior_revision:
                    prior = next((m for m in prior_revision.content.get('movements', [])
                                  if m['id'] == data['movementId']), {}) if prior_revision.entry_id == LEDGER else {}
                    correction = prior.get('lastCorrection') or {}
                    if (prior_revision.actor_id == request.user.pk and prior.get('productId') == data['productId']
                            and correction.get('id') == str(command) and correction.get('reason') == data['reason']
                            and quantity(correction.get('previousQuantity')) == data['expectedQuantity']
                            and correction.get('previousDate') == data['expectedDate'].isoformat()
                            and prior.get('date') == data['date'].isoformat()
                            and correction.get('previousCorrectionId') == expected_id
                            and quantity(prior.get('quantity')) == data['quantity']):
                        return Response({'version': prior_revision.version})
                    return Response({'detail': 'This correction ID was already used.'}, status=status.HTTP_409_CONFLICT)
                content = deepcopy(entry.content)
                movements = rows(content['movements'])
                movement = movements.get(data['movementId'])
                if not movement or movement.get('productId') != data['productId']:
                    raise NotFound('This movement belongs to a source document or is no longer available.')
                require(not any(movement.get(field) for field in LINK_FIELDS)
                        and movement.get('movementPurpose') != 'sale'
                        and not any(row.get('reversalOf') == movement['id'] for row in movements.values()),
                        'Correct linked purchases, dispatches, manufacturing and reversals through their source workflow.')
                previous = quantity(movement['quantity'], True)
                previous_date = movement.get('date')
                if (previous != data['expectedQuantity'] or previous_date != data['expectedDate'].isoformat()
                        or (movement.get('lastCorrection') or {}).get('id') != expected_id):
                    return Response(conflict, status=status.HTTP_409_CONFLICT)
                require(previous != data['quantity'] or previous_date != data['date'].isoformat(),
                        'Change the date or quantity before saving.')
                product = FinishedStockItem.objects.select_for_update().filter(pk=data['productId']).first()
                require(product and product.unit == movement.get('unit') and movement.get('type') in ('IN', 'OUT'),
                        'The movement must match the product and its stock unit.')
                require(product.opening_date <= data['date'] <= timezone.localdate(),
                        'Movement date must be on or after opening and cannot be in the future.')
                book = Book.all_objects.filter(pk=1).first()
                if book:
                    require(all(day >= book.start_date and (not book.closed_through or day > book.closed_through)
                                for day in (dated(previous_date), data['date'])),
                            'This correction touches a closed period or a date before the accounting cutover.')
                posting = PostingEvent.all_objects.select_for_update().filter(
                    company_id=1, pk=f"finished-movement:{movement['id']}",
                ).first()
                require(not posting or not (posting.document_id or posting.cancelled),
                        'This movement has accounting history. Correct it through Accounting before changing stock.')
                if previous != data['quantity']:
                    correct_quantity(movement, data['quantity'])
                movement['date'] = data['date'].isoformat()
                movement['lastCorrection'] = {
                    'id': str(command), 'reason': data['reason'], 'previousQuantity': float(previous),
                    'previousCorrectionId': expected_id, 'previousDate': previous_date,
                }
                validate_stock_balances(movements, rows(content['allocations']), {str(product.pk): product}, {str(product.pk)})
                digest = canonical(content)
                version = entry.version + 1
                if not SharedEntry.objects.filter(pk=LEDGER, version=entry.version).update(
                    version=version, content=content, updated_at=timezone.now(), updated_by=request.user,
                ):
                    return Response(conflict, status=status.HTTP_409_CONFLICT)
                EntryRevision.objects.create(entry=entry, version=version, command_id=command, actor=request.user,
                                             content=content, content_hash=digest)
                if posting:
                    payload = dict(posting.payload)
                    for key in ('value', 'currency', 'receiptCostSource'):
                        payload.pop(key, None)
                    posting.payload = {**payload, 'quantity': str(data['quantity']), 'date': movement['date'], **recorded_cost(movement)}
                    posting.save(update_fields=['payload'])
                return Response({'version': version})
        except IntegrityError:
            return Response(conflict, status=status.HTTP_409_CONFLICT)

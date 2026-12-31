from django.db.models.signals import post_save
from django.dispatch import receiver
from inventory.models import RawMovement
from .integration import enqueue


@receiver(post_save, sender=RawMovement, dispatch_uid='accounting_raw_movement')
def raw_movement(sender, instance, created, raw=False, **kwargs):
    if not created or raw or not instance.created_by_id: return
    source_id = str(instance.pk)
    if source_id.startswith('grn:'):
        # An AccountERP-linked GRN posts its receipt directly to the stock ledger
        # in purchase_received(). Do not also enqueue the generic RawMovement
        # event, which would let the same receipt be posted again from the queue.
        from erp.models import GoodsReceivedLine
        line = (GoodsReceivedLine.objects
                .select_related('note__purchase_order')
                .filter(pk=source_id.removeprefix('grn:')).first())
        if (line and line.note.purchase_order_id
                and line.note.purchase_order.accounting_order_id):
            return
    p={'kind':'stock-receipt' if instance.movement_type=='IN' else 'stock-issue',
       'number':'VAL-RAW-'+str(instance.pk),'date':str(instance.date),'item':'raw:'+str(instance.material_id),
       'unit':instance.material.unit,'quantity':str(instance.quantity),
       'contra':'2300' if instance.movement_type=='IN' else '1600'}
    enqueue('raw-movement:'+str(instance.pk),p,instance.created_by)

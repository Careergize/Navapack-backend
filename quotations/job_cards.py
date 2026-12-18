"""Create reviewable job cards for every approved quotation line."""
from copy import deepcopy
from uuid import uuid4

from django.utils import timezone

from erp.models import WorkflowJob
from erp.production_workflow import allocate, event


def ensure_quotation_job(order, manager):
    # Call while holding the order lock, in the approval transaction.
    job = WorkflowJob.objects.filter(order=order).first()
    if job:
        return job
    items = order.data.get('items', [])
    if any(item['fulfillmentSource'] == 'manufacturing' for item in items):
        job = allocate(order, manager)
    else:
        job = WorkflowJob.objects.create(order=order, data={})
        job.data = {
            'id': 'wf-job-' + str(uuid4()), 'jobCardNumber': f'JC-W{job.pk:05d}',
            'origin': 'sales_order', 'salesOrderId': order.data['id'],
            'salesOrderNumber': order.data['orderNumber'],
            'customerName': order.data['customerName'], 'modelName': 'Approved quotation',
            'qty': 0, 'status': 'PendingApproval', 'department': 'Production Manager',
            'stages': [], 'manufacturingItems': [], 'persistedWorkflow': True,
            'workflowKey': job.pk, 'workflowVersion': 1,
            'createdDate': timezone.localdate().isoformat(), 'requiredDate': '', 'activityHistory': [],
        }
    card = job.data
    card.update(quotationId=order.data.get('quotationId'),
                quotationRevisionId=order.data.get('quotationRevisionId'),
                quotationNumber=order.data.get('quotationNumber'))
    for child in card['manufacturingItems']:
        child['quotationNumber'] = order.data.get('quotationNumber')
    for item in items:
        if item['fulfillmentSource'] == 'manufacturing':
            continue
        card['manufacturingItems'].append({
            'id': 'wf-item-' + str(uuid4()), 'parentJobCardId': card['id'],
            'jobCardNumber': card['jobCardNumber'], 'salesOrderId': order.data['id'],
            'salesOrderItemId': item['id'], 'salesOrderNumber': order.data['orderNumber'],
            'quotationLineId': item.get('quotationLineId', item['id']),
            'quotationNumber': order.data.get('quotationNumber'),
            'quotationSnapshot': deepcopy(item), 'finishedProductId': item.get('itemId'),
            'customerName': order.data['customerName'], 'product': item['itemName'],
            'modelName': 'Production setup required', 'qty': item['quantity'], 'unit': item['unit'],
            'requiredDate': item.get('requiredDate', ''), 'createdDate': card['createdDate'],
            'specifications': item.get('specifications', ''),
            'productionRequirements': 'Created from the approved quotation. Configure production materials, routing and costing before production approval.',
            'status': 'PendingApproval', 'department': 'Production Manager', 'stages': [],
            'productionStages': [], 'requiredMaterials': [], 'routingRevision': 1,
            'persistedWorkflow': True, 'workflowKey': job.pk,
            'activityHistory': [event(manager, 'Job Card created from approved quotation',
                                      'Production Manager', 'Quotation quantities and specifications copied for production preparation.')],
        })
    job.save(update_fields=['data'])
    order.data = {**order.data, 'jobCardIds': [card['id']]}
    order.save(update_fields=['data', 'updated_at'])
    return job

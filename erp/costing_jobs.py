"""Bind a standalone production job to an immutable copy of a saved costing mix."""
from copy import deepcopy
from decimal import Decimal
from rest_framework import serializers
from .models import SharedEntry


def update_job_mix(item, user, command_id):
    """Save a 100 kg recipe within the job creation transaction."""
    from rest_framework.exceptions import PermissionDenied
    from .models import EntryRevision
    from .production_workflow import fail, number
    from .shared_entries import SCOPES, canonical, permitted, validate_content

    if not permitted(user, SCOPES['costing-mixing'][1], 'change_sharedentry'):
        raise PermissionDenied('Costing Mixing edit access is required to save recipe changes.')
    entry = SharedEntry.objects.select_for_update().filter(key='costing-mixing').first()
    if not entry or entry.version != item.get('costingMixVersion'):
        fail('Costing mixing changed. Reload the saved product recipe.')
    content = deepcopy(entry.content)
    mix = next((row for row in content if row['id'] == item.get('costingMixId')), None)
    if not mix:
        fail('The selected costing product no longer exists.')
    edits = item['costingMixEdits']
    if (not isinstance(edits, dict) or set(edits) != {row['id'] for row in mix['lines']}
            or any(not isinstance(edit, dict) or set(edit) != {'item', 'actualKg'}
                   for edit in edits.values())):
        fail('Enter a material and quantity for each saved mixing row.')
    for row in mix['lines']:
        row.update(edits[row['id']])
    validate_content('costing-mixing', content, entry.content, user)
    if sum(number(row['actualKg']) for row in mix['lines']) != Decimal('100'):
        fail('Mixing quantities must total 100 kg.')
    entry.content = content
    entry.version += 1
    entry.updated_by = user
    entry.save(update_fields=['content', 'version', 'updated_by', 'updated_at'])
    EntryRevision.objects.create(entry=entry, version=entry.version, command_id=command_id,
                                 content_hash=canonical(content), content=content, actor=user)
    item['costingMixVersion'] = entry.version


def actual_mix_batch(item):
    """Resolve the saved actual recipe as one batch, using exact stock names."""
    from inventory.models import RawMaterial
    from .production_workflow import fail, number
    entry = SharedEntry.objects.select_for_update().filter(key='costing-mixing').first()
    mix = next((row for row in entry.content if row['id'] == item.get('costingMixId')), None) if entry else None
    if not mix or item.get('costingMixVersion') != entry.version:
        fail('Costing mixing changed. Reload the saved product recipe.')
    mappings, total = {}, Decimal(0)
    for row in mix.get('lines', []):
        if row.get('actualKg') is None:
            fail('Complete Actual Mixing for every material in the Costing module.')
        amount = number(row['actualKg'])
        total += amount
        if not amount:
            continue
        name = ' '.join(str(row.get('item', '')).split()).casefold()
        matches = [raw for raw in RawMaterial.objects.filter(unit='kg')
                   if ' '.join(raw.name.split()).casefold() == name]
        if len(matches) != 1:
            fail(f"Match '{row.get('item', '')}' to one unique kg raw-material record in Inventory before creating the Job Card.")
        mappings[row['id']] = matches[0].pk
    number(total, True)
    return {'mixingBasis': 'actualKg', 'mixingOutputKG': float(total), 'mixingMaterials': mappings,
            'quantity': float(total), 'unit': 'kg'}


def costing_job_recipe(item):
    from .production_workflow import fail, number
    if item.get('itemId'):
        fail('Choose a costing product or an exact Finished Goods variant; linking output stock requires a separate confirmed variant mapping.')
    entry = SharedEntry.objects.select_for_update().filter(key='costing-mixing').first()
    mix = next((row for row in entry.content if row['id'] == item.get('costingMixId')), None) if entry else None
    if not mix:
        fail('The selected costing product no longer exists. Reload products.')
    if item.get('costingMixVersion') != entry.version:
        error = serializers.ValidationError('Costing mixing changed. Reload and review the product mixing before creating the Job Card.')
        raise error
    if item.get('unit') != 'kg':
        fail('Costing mixing production uses kg. Configure explicit output conversion before using other units.')
    basis = item.get('mixingBasis')
    if basis not in ('kg', 'actualKg'):
        fail('Select saved Kgs or Actual Mixing as the production recipe basis.')
    mappings = item.get('mixingMaterials')
    if not isinstance(mappings, dict):
        fail('Link each positive mixing row to its raw-material stock record.')
    recipe = []
    for row in mix['lines']:
        if row.get(basis) is None:
            fail('Complete Actual Mixing for every row before using that recipe basis.')
        amount = number(row[basis])
        if amount > 0:
            recipe.append({'materialId': mappings.get(row['id']), 'unit': 'kg', 'quantity': float(amount)})
    if not recipe or sum(Decimal(str(row['quantity'])) for row in recipe) <= 0:
        fail('The selected mixing recipe must contain a positive quantity.')
    output = number(item.get('mixingOutputKG'), True)
    name = mix['product'] + (f" - {mix['colour']}" if mix.get('colour') else '')
    model = {'name': name, 'productionBatchQuantity': float(output), 'productionBatchUnit': 'kg',
             'recipeMode': 'quantities', 'recipe': recipe}
    snapshot = {'mix': deepcopy(mix), 'version': entry.version, 'basis': basis, 'productionModel': deepcopy(model),
                'outputKG': float(output), 'materialLinks': deepcopy(mappings)}
    prices = SharedEntry.objects.select_for_update().filter(key='product-prices').first()
    price = next((row for row in prices.content if row.get('mixId') == mix['id']), None) if prices else None
    if price:
        snapshot.update(priceRecord=deepcopy(price), priceVersion=prices.version)
    return model, snapshot


def job_model_data(child):
    if child.get('costingMixing'):
        return deepcopy(child['costingMixing']['productionModel'])
    from .models import ProductionModelRevision
    if not child.get('modelId'):
        from rest_framework.exceptions import ValidationError
        raise ValidationError('This quotation Job Card needs a production model before planned costing can be prepared.')
    return ProductionModelRevision.objects.get(model_id=child['modelId'], revision=child['modelRevision']).data

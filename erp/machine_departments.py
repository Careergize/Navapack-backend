"""Machine links use stable IDs from the existing shared department master."""
from rest_framework import serializers
from .models import SharedEntry, ProductionMachine


def saved_departments():
    content = SharedEntry.objects.filter(pk='master-departments').values_list('content', flat=True).first() or []
    return [row for row in content if isinstance(row, dict) and row.get('id') is not None and str(row.get('name', '')).strip()]


def department_for_machine(data, departments=None):
    rows = saved_departments() if departments is None else departments
    department_id = data.get('departmentId')
    if department_id:
        matches = [row for row in rows if str(row['id']) == str(department_id)]
    else:
        name = str(data.get('department', '')).strip().casefold()
        matches = [row for row in rows if str(row['name']).strip().casefold() == name]
    if len(matches) == 1:
        return {'departmentId': str(matches[0]['id']), 'department': str(matches[0]['name']).strip()}
    return {'departmentId': str(department_id or ''), 'department': data.get('department', '')}


def validate_machine_department(data):
    rows = saved_departments()
    resolved = department_for_machine(data, rows)
    if not resolved['departmentId'] or not any(str(row['id']) == resolved['departmentId'] for row in rows):
        raise serializers.ValidationError({'departmentId': 'Select an existing department from Masters → Departments.'})
    return resolved


def validate_departments(content, previous):
    ids, names = set(), set()
    for row in content:
        department_id = serializers.CharField(max_length=150).run_validation(row.get('id'))
        name = serializers.CharField(max_length=150).run_validation(row.get('name'))
        if department_id in ids or name.casefold() in names:
            raise serializers.ValidationError('Department IDs and names must be unique.')
        ids.add(department_id)
        names.add(name.casefold())
    previous = previous or []
    for machine in ProductionMachine.objects.all():
        department = department_for_machine(machine.data, previous)
        if department['departmentId'] and department['departmentId'] not in ids:
            raise serializers.ValidationError(f'Department is linked to machine {machine.name}. Reassign the machine before deleting the department.')


def sync_machine_departments(previous, current):
    # Preserve links through department renames, including unambiguous legacy names.
    for machine in ProductionMachine.objects.all():
        old = department_for_machine(machine.data, previous or current)
        if old['departmentId']:
            updated = department_for_machine(old, current)
            if any(machine.data.get(key) != value for key, value in updated.items()):
                machine.data = {**machine.data, **updated}
                machine.save(update_fields=['data', 'updated_at'])

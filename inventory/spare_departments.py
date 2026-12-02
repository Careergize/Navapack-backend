from erp.machine_departments import saved_departments


def spare_department_choices(existing=''):
    # Old stored labels remain valid while new UI choices come from the master.
    from .catalogue_service import DEPARTMENTS
    return list(dict.fromkeys(['', *DEPARTMENTS, *[str(row['name']).strip() for row in saved_departments()], *([existing] if existing else [])]))

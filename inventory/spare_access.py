def is_spare_admin(user):
    return bool(user.is_authenticated and user.is_active and (user.is_superuser or user.effective_role == 'admin'))

from django.contrib.auth.models import AbstractUser, Permission
from django.db import models


class RoleCode(models.TextChoices):
    ADMIN = 'admin', 'Admin'
    RECEPTIONIST = 'receptionist', 'Receptionist'
    PRODUCTION_MANAGER = 'production_manager', 'Production Manager'
    STORE_KEEPER = 'store_keeper', 'Store Keeper'
    PRODUCTION_OPERATOR = 'production_operator', 'Production Operator'
    RECYCLING_OPERATOR = 'recycling_operator', 'Recycling Operator'
    ACCOUNTS = 'accounts', 'Accounts'
    QC_INSPECTOR = 'qc_inspector', 'QC Inspector'
    QC_SUPERVISOR = 'qc_supervisor', 'QC Supervisor'
    PROJECT_MANAGER = 'project_manager', 'Project Manager'


class Role(models.Model):
    code = models.CharField(max_length=32, choices=RoleCode.choices, unique=True)
    name = models.CharField(max_length=100)
    is_active = models.BooleanField(default=True)
    permissions = models.ManyToManyField(Permission, blank=True, related_name='erp_roles')

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class User(AbstractUser):
    # ERP identities coexist with the marketing/HR auth.User model.
    groups = models.ManyToManyField('auth.Group', blank=True, related_name='erp_user_set', related_query_name='erp_user')
    user_permissions = models.ManyToManyField(Permission, blank=True, related_name='erp_user_set', related_query_name='erp_user')
    Role = RoleCode
    # Retained for compatibility with existing records and integrations.
    role = models.CharField(max_length=32, choices=RoleCode.choices, default=RoleCode.RECEPTIONIST)
    assigned_role = models.ForeignKey('accounts.Role', on_delete=models.PROTECT, null=True, blank=True, related_name='users')
    department = models.CharField(max_length=100, blank=True)

    def has_perm(self, perm, obj=None):
        if not self.is_active:
            return False
        if self.is_superuser:
            return True
        from .backends import RolePermissionBackend
        return RolePermissionBackend().has_perm(self, perm, obj)

    def has_module_perms(self, app_label):
        if not self.is_active:
            return False
        if self.is_superuser:
            return True
        from .backends import RolePermissionBackend
        return RolePermissionBackend().has_module_perms(self, app_label)

    @property
    def effective_role(self):
        if self.assigned_role_id:
            return self.assigned_role.code if self.assigned_role.is_active else ''
        # Keep legacy createsuperuser accounts consistent with the existing
        # Admin profile shown by login. Explicit assigned roles take precedence.
        if self.is_superuser and self.is_active and self.role == RoleCode.RECEPTIONIST:
            return RoleCode.ADMIN
        return self.role


class FinanceEntitlement(models.Model):
    """Explicit local eligibility only; never substitutes for Frappe permissions.

    No grants are seeded from roles, staff status or superuser status. Mapping an
    identity does not prove that it exists or is enabled in the target site.
    """
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='finance_entitlement')
    frappe_user = models.CharField(max_length=140)
    enabled = models.BooleanField(default=False)
    expires_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)


class ERPSession(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    refresh_jti = models.CharField(max_length=64, blank=True)
    expires_at = models.DateTimeField()
    revoked = models.BooleanField(default=False)

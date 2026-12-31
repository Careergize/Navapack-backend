from django.contrib.auth.models import Permission
from rest_framework.test import APITestCase

from .models import Role, User


class RoleManagementTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser('role-admin', password='Admin-test-password-938!')
        self.client.force_authenticate(self.admin)

    def test_custom_role_can_be_assigned_and_grants_selected_permission(self):
        permission = Permission.objects.get(content_type__app_label='accounts', codename='view_role')
        response = self.client.post('/api/erp/roles/', {
            'name': 'Marketing Person', 'code': 'marketing_person',
            'permissions': [permission.pk], 'is_active': True,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        role_id = response.data['id']
        listing = self.client.get('/api/erp/roles/')
        self.assertIn(role_id, [r['id'] for r in listing.data['results']])
        response = self.client.post('/api/erp/users/', {
            'username': 'marketing-test', 'password': 'Marketing-test-password-938!',
            'assigned_role': role_id,
        }, format='json')
        self.assertEqual(response.status_code, 201, response.data)
        user = User.objects.get(username='marketing-test')
        self.assertEqual(user.effective_role, 'marketing_person')
        self.assertTrue(user.has_perm('accounts.view_role'))
        self.assertFalse(user.has_perm('accounts.change_role'))
        self.assertEqual(self.client.patch(f'/api/erp/roles/{role_id}/', {'is_active': False}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(f'/api/erp/roles/{role_id}/', {'code': 'other'}, format='json').status_code, 400)
        self.assertEqual(self.client.patch(f'/api/erp/roles/{role_id}/', {'name': 'Marketing Officer'}, format='json').status_code, 200)

    def test_validation_and_access(self):
        Role.objects.create(name='Marketing', code='marketing', is_active=False)
        for payload in [
            {'name': 'Other', 'code': 'marketing'},
            {'name': 'marketing', 'code': 'other'},
            {'name': 'Invalid', 'code': 'Invalid Code'},
        ]:
            self.assertEqual(self.client.post('/api/erp/roles/', payload, format='json').status_code, 400)
        role = Role.objects.get(code='marketing')
        self.assertEqual(self.client.post('/api/erp/users/', {
            'username': 'inactive-role-user', 'password': 'Marketing-test-password-938!',
            'assigned_role': role.pk,
        }, format='json').status_code, 400)
        self.assertEqual(self.client.get('/api/erp/roles/available-permissions/').status_code, 200)
        self.client.force_authenticate(User.objects.create_user('ordinary', password='Ordinary-test-password-938!'))
        self.assertEqual(self.client.get('/api/erp/roles/').status_code, 403)
        self.assertEqual(self.client.post('/api/erp/roles/', {'name': 'Other', 'code': 'other'}).status_code, 403)

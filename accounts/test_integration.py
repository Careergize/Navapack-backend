from django.contrib.auth.models import User as HRUser, Group, Permission
from django.test import override_settings
from rest_framework.authtoken.models import Token
from rest_framework.test import APITestCase
from .models import User, Role


@override_settings(REST_FRAMEWORK={
    'DEFAULT_AUTHENTICATION_CLASSES': ['rest_framework.authentication.TokenAuthentication', 'rest_framework.authentication.SessionAuthentication'],
    'DEFAULT_THROTTLE_RATES': {'erp_login': '1000/min', 'anon': '1000/min', 'user': '1000/min'},
})
class IntegratedPortalTests(APITestCase):
    def setUp(self):
        self.hr = HRUser.objects.create_user('hr-login', email='hr@example.invalid', password='HR-test-password-123!')
        self.erp = User.objects.create_user('erp-login', email='erp@example.invalid', password='ERP-test-password-123!', assigned_role=Role.objects.get(code='store_keeper'))

    def login(self):
        response = self.client.post('/api/erp/auth/login/', {'username': self.erp.email, 'password': 'ERP-test-password-123!'}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def test_login_restore_role_and_refresh_rotation(self):
        data = self.login()
        self.assertEqual(data['user']['role'], 'store_keeper')
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + data['access'])
        self.assertEqual(self.client.get('/api/erp/auth/me/').data['id'], self.erp.pk)
        response = self.client.post('/api/erp/auth/refresh/', {'refresh': data['refresh']}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotEqual(response.data['refresh'], data['refresh'])
        self.assertEqual(self.client.post('/api/erp/auth/refresh/', {'refresh': data['refresh']}, format='json').status_code, 401)

    def test_tokens_and_passwords_do_not_cross_portals(self):
        hr_token = Token.objects.create(user=self.hr)
        self.client.credentials(HTTP_AUTHORIZATION='Token ' + hr_token.key)
        self.assertEqual(self.client.get('/api/erp/auth/me/').status_code, 401)
        data = self.login()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + data['access'])
        self.assertEqual(self.client.get('/api/users/').status_code, 401)
        self.assertEqual(self.client.post('/api/erp/auth/login/', {'username': self.hr.email, 'password': 'HR-test-password-123!'}, format='json').status_code, 401)

    def test_logout_revokes_access_and_refresh(self):
        data = self.login()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + data['access'])
        self.assertEqual(self.client.post('/api/erp/auth/logout/').status_code, 204)
        self.assertEqual(self.client.get('/api/erp/auth/me/').status_code, 401)
        self.assertEqual(self.client.post('/api/erp/auth/refresh/', {'refresh': data['refresh']}, format='json').status_code, 401)

    def test_hr_group_membership_does_not_grant_erp_permission(self):
        permission = Permission.objects.get(content_type__app_label='accounts', codename='change_user')
        group = Group.objects.create(name='HR-only administration')
        group.permissions.add(permission)
        self.hr.groups.add(group)
        self.assertFalse(self.erp.has_perm('accounts.change_user'))
        self.erp.groups.add(group)
        self.assertTrue(User.objects.get(pk=self.erp.pk).has_perm('accounts.change_user'))

    def test_public_products_and_erp_products_have_separate_access(self):
        self.assertEqual(self.client.get('/api/products/').status_code, 200)
        self.assertEqual(self.client.get('/api/erp/products/').status_code, 401)
        data = self.login()
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + data['access'])
        self.assertEqual(self.client.get('/api/erp/users/').status_code, 403)

    def test_login_preflight_from_both_frontend_ports(self):
        for port in (3000, 3001):
            response = self.client.options('/api/erp/auth/login/', HTTP_ORIGIN=f'http://localhost:{port}', HTTP_ACCESS_CONTROL_REQUEST_METHOD='POST', HTTP_ACCESS_CONTROL_REQUEST_HEADERS='content-type')
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response['Access-Control-Allow-Origin'], f'http://localhost:{port}')

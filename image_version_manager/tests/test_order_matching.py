import unittest
from unittest.mock import MagicMock, patch
from contextlib import contextmanager
from io import StringIO
import image_version_manager_server as server


class OrderPermissionsTests(unittest.TestCase):
    def setUp(self):
        self.auth = MagicMock()
        self.user = {'id': 1, 'username': 'reader', 'role': 'user', 'status': 'active', 'permissions': []}
        self.auth.get_session.side_effect = lambda _: self.user
        self.app = server.create_app({'TESTING': True, 'SECRET_KEY': 'test-secret-' * 4, 'AUTH_STORE': self.auth})
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session['token'] = 'test-token'
            session['csrf'] = 'test-csrf'

    def test_no_permission_cannot_read_or_write(self):
        self.assertEqual(self.client.get('/orders').status_code, 403)
        self.assertEqual(self.client.get('/api/orders/candidates?source_id=1').status_code, 403)
        self.assertEqual(self.client.post('/api/orders/manual-match', json={}, headers={'X-CSRF-Token': 'test-csrf'}).status_code, 403)

    def test_readonly_cannot_write_even_with_explicit_permission(self):
        self.user.update(role='readonly', permissions=['orders.view', 'orders.match'])
        self.assertEqual(self.client.post('/api/orders/manual-match', json={}, headers={'X-CSRF-Token': 'test-csrf'}).status_code, 403)

    def test_writer_still_requires_csrf(self):
        self.user['permissions'] = ['orders.view', 'orders.match']
        self.assertEqual(self.client.post('/api/orders/manual-match', json={}).status_code, 403)

    def test_orders_only_home_hides_image_module_and_cannot_read_image_api(self):
        self.user['permissions'] = ['orders.view']
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'href="/orders"', response.data)
        self.assertNotIn(b'href="/images"', response.data)
        for path in ['/api/images?skc=TEST', '/api/images.xlsx?skc=TEST', '/api/versions']:
            self.assertEqual(self.client.get(path).status_code, 403)

    def test_no_modules_home_has_no_module_links(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'href="/images"', response.data)
        self.assertNotIn(b'href="/orders"', response.data)

    def test_home_only_lists_authorized_modules(self):
        self.user['permissions'] = ['images.view']
        response = self.client.get('/')
        self.assertIn(b'href="/images"', response.data)
        self.assertNotIn(b'href="/orders"', response.data)
        self.user['role'] = 'admin'
        response = self.client.get('/')
        for path in [b'/images', b'/orders', b'/admin']:
            self.assertIn(b'href="' + path + b'"', response.data)

    def test_image_view_does_not_grant_edit(self):
        self.user['permissions'] = ['images.view']
        response = self.client.put('/api/versions', json={}, headers={'X-CSRF-Token':'test-csrf'})
        self.assertEqual(response.status_code, 403)

    def test_shared_session_has_no_anonymous_bypass(self):
        self.auth.get_session.side_effect = None
        self.auth.get_session.return_value = None
        self.assertEqual(self.client.get('/orders').status_code, 302)
        self.assertEqual(self.client.get('/api/orders/candidates?source_id=1').status_code, 401)

    def test_authorized_page_renders_and_audits(self):
        self.user['permissions'] = ['orders.view']
        import order_matching
        cursor = MagicMock()
        cursor.fetchone.return_value = (0,)
        cursor.fetchall.side_effect = [[], []]
        cursor.description = []
        @contextmanager
        def database():
            yield cursor
        with patch.object(order_matching, 'database', database):
            response = self.client.get('/orders')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'class="manual-match"', response.data)
        self.assertEqual(self.auth.record.call_args.args[1], 'orders.read')


if __name__ == '__main__':
    unittest.main()

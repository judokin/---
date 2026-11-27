"""认证/API 边界回归：仅使用模拟认证存储，不读取真实配置或连接数据库。"""

import json
import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

import psycopg2

from image_version_manager.image_manager_auth import AuthError
import image_version_manager.image_version_manager_server as server


ADMIN = {"id": 7, "username": "admin_demo", "display_name": "管理员", "role": "admin", "status": "active"}
USER = {"id": 12, "username": "user_demo", "display_name": "测试用户", "role": "user", "status": "active", "permissions": ["images.view", "images.edit"]}
CSRF = "unit-test-csrf-token"
TOKEN = "unit-test-random-session-token"


class SecurityRouteTests(unittest.TestCase):
    def setUp(self):
        self.store = MagicMock()
        self.versions = MagicMock()
        self.versions.read.return_value = {"versions": [], "revision": "a" * 64, "shared": True}
        self.versions.write.return_value = {"versions": [], "revision": "b" * 64, "shared": True}
        self.store.get_session.return_value = None
        self.store.list_users.return_value = [dict(USER)]
        self.store.list_audit.return_value = {"items": [], "page": 1, "has_more": False}
        self.config = {
            "TESTING": True,
            "PG_CONFIG_PATH": Path("unused-test-private.config"),
            "TRUSTED_HOSTS": ["localhost", "127.0.0.1", "[::1]", "images.example.com"],
            "PUBLIC_ORIGIN": "",
            "SECRET_KEY": "security-route-test-only-secret-1234567890",
            "TRUSTED_PROXY_IPS": "",
            "AUTH_STORE": self.store,
            "VERSION_STORE": self.versions,
        }
        self.app = server.create_app(self.config)
        self.client = self.app.test_client()
        connection_patch = patch.object(
            server.psycopg2, "connect", side_effect=AssertionError("Tests must not connect to PostgreSQL")
        )
        self.database = connection_patch.start()
        self.addCleanup(connection_patch.stop)

    def sign_in(self, user=USER, client=None):
        client = client or self.client
        self.store.get_session.return_value = dict(user)
        with client.session_transaction() as cookie:
            cookie["token"] = TOKEN
            cookie["csrf"] = CSRF

    def write(self, method, path, body=None, **kwargs):
        headers = {"X-CSRF-Token": CSRF, **kwargs.pop("headers", {})}
        if body is not None:
            kwargs["json"] = body
        return self.client.open(path, method=method, headers=headers, **kwargs)

    def assert_security_headers(self, response):
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])

    def test_anonymous_business_pages_redirect_without_store_reads(self):
        for path in ("/", "/image_version_manager.html", "/admin"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.headers["Location"], "/login")
                self.assert_security_headers(response)
        self.store.get_session.assert_not_called()
        self.store.list_users.assert_not_called()
        self.database.assert_not_called()

    def test_anonymous_api_denied_before_query_validation_or_data_access(self):
        with patch.object(server, "read_rows") as rows:
            for method, path in (
                ("GET", "/api/images"), ("GET", "/api/skcs?q=ABC"),
                ("GET", "/api/admin/users"), ("GET", "/api/admin/audit"),
                ("POST", "/api/admin/users"), ("POST", "/api/activity"),
                ("POST", "/api/auth/logout"), ("POST", "/api/auth/password"),
                ("GET", "/api/versions"), ("PUT", "/api/versions"),
            ):
                with self.subTest(method=method, path=path):
                    response = self.client.open(path, method=method, json={})
                    self.assertEqual(response.status_code, 401)
                    self.assert_security_headers(response)
            rows.assert_not_called()
        self.store.create_user.assert_not_called()
        self.store.record.assert_not_called()

    def test_public_health_and_session_need_no_database(self):
        response = self.client.get("/api/health")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["ok"])
        response = self.client.get("/api/auth/session")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json["user"])
        self.assertGreaterEqual(len(response.json["csrf_token"]), 32)
        cookie = response.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.database.assert_not_called()
        self.store.get_session.assert_not_called()

    def test_authenticated_session_is_resolved_again_on_every_request(self):
        self.sign_in()
        for _ in range(2):
            response = self.client.get("/api/auth/session")
            self.assertEqual(response.json["user"], USER)
            self.assertEqual(response.json["csrf_token"], CSRF)
            self.assertNotIn("token", response.json)
        self.assertEqual(self.store.get_session.call_count, 2)
        self.store.get_session.assert_called_with(TOKEN)

    def test_revoked_or_expired_session_clears_cookie_and_blocks_api(self):
        self.sign_in()
        self.store.get_session.return_value = None
        with patch.object(server, "read_rows") as rows:
            response = self.client.get("/api/images?skc=ABC")
            self.assertEqual(response.status_code, 401)
            rows.assert_not_called()
        with self.client.session_transaction() as cookie:
            self.assertNotIn("token", cookie)
            self.assertNotIn("csrf", cookie)

    def test_login_requires_pre_authentication_csrf(self):
        response = self.client.post("/api/auth/login", json={"username": "user_demo", "password": "not-a-real-password"})
        self.assertEqual(response.status_code, 403)
        csrf = self.client.get("/api/auth/session").json["csrf_token"]
        for supplied in ("", "wrong-token", "你好"):
            with self.subTest(supplied=supplied):
                response = self.client.post("/api/auth/login", json={}, headers={"X-CSRF-Token": supplied})
                self.assertEqual(response.status_code, 403)
        self.store.login.assert_not_called()
        self.assertTrue(csrf)

    def test_login_rotates_session_and_csrf_without_returning_raw_token(self):
        before = self.client.get("/api/auth/session").json["csrf_token"]
        self.store.login.return_value = {"user": dict(USER), "token": "new-server-session-token"}
        response = self.client.post("/api/auth/login", json={"username": USER["username"], "password": "not-a-real-password"}, headers={"X-CSRF-Token": before})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["user"], USER)
        self.assertNotEqual(response.json["csrf_token"], before)
        self.assertNotIn("token", response.json)
        with self.client.session_transaction() as cookie:
            self.assertEqual(cookie["token"], "new-server-session-token")
            self.assertTrue(cookie.permanent)
        self.store.login.assert_called_once()
        self.assertEqual(self.store.login.call_args.args[:2], (USER["username"], "not-a-real-password"))
        self.store.logout.assert_not_called()

    def test_relogin_revokes_previous_session(self):
        self.sign_in()
        self.store.login.return_value = {"user": dict(USER), "token": "replacement-token"}
        response = self.write("POST", "/api/auth/login", {"username": USER["username"], "password": "not-a-real-password"})
        self.assertEqual(response.status_code, 200)
        self.store.logout.assert_called_once()
        self.assertEqual(self.store.logout.call_args.args[0], TOKEN)

    def test_login_json_object_is_required(self):
        self.client.get("/api/auth/session")
        with self.client.session_transaction() as cookie:
            cookie["csrf"] = CSRF
        for body in ([], None, "string"):
            response = self.client.post("/api/auth/login", data=json.dumps(body), content_type="application/json", headers={"X-CSRF-Token": CSRF})
            self.assertEqual(response.status_code, 400)
        response = self.client.post("/api/auth/login", data="username=a", headers={"X-CSRF-Token": CSRF})
        self.assertEqual(response.status_code, 415)
        self.store.login.assert_not_called()

    def test_mutations_require_correct_csrf(self):
        self.sign_in(ADMIN)
        for method, path in (
            ("POST", "/api/auth/logout"), ("POST", "/api/auth/password"),
            ("POST", "/api/admin/users"), ("PATCH", "/api/admin/users/12"),
            ("DELETE", "/api/admin/users/12"), ("POST", "/api/activity"),
            ("PUT", "/api/versions"),
        ):
            with self.subTest(method=method, path=path):
                response = self.client.open(path, method=method, json={})
                self.assertEqual(response.status_code, 403)
        self.store.logout.assert_not_called()
        self.store.change_password.assert_not_called()
        self.store.create_user.assert_not_called()
        self.store.set_user_status.assert_not_called()

    def test_logout_revokes_current_session_and_clears_cookie(self):
        self.sign_in()
        response = self.write("POST", "/api/auth/logout")
        self.assertEqual(response.status_code, 200)
        self.store.logout.assert_called_once()
        self.assertEqual(self.store.logout.call_args.args[0], TOKEN)
        with self.client.session_transaction() as cookie:
            self.assertEqual(dict(cookie), {})

    def test_shared_versions_accept_normal_users_and_derive_actor_from_session(self):
        self.sign_in()
        response = self.client.get("/api/versions")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["shared"])
        self.assertEqual(self.versions.read.call_args.args[:2], (USER["id"], TOKEN))
        body = {"revision": "a" * 64, "versions": [], "action": "version.rename"}
        response = self.write("PUT", "/api/versions", body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.versions.write.call_args.args[:3], (USER["id"], TOKEN, body))
        self.assert_security_headers(response)

    def test_shared_versions_reject_cross_site_or_revoked_session_before_writes(self):
        self.sign_in()
        for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.assertEqual(self.write("PUT", "/api/versions", {}, headers=headers).status_code, 403)
        self.store.get_session.return_value = None
        self.assertEqual(self.write("PUT", "/api/versions", {}).status_code, 401)
        self.versions.write.assert_not_called()

    def test_shared_versions_report_conflicts_and_hide_database_error_details(self):
        self.sign_in()
        self.versions.write.side_effect = AuthError("共享版本冲突", 409)
        self.assertEqual(self.write("PUT", "/api/versions", {}).status_code, 409)
        self.versions.read.side_effect = psycopg2.OperationalError("private-host-password")
        response = self.client.get("/api/versions")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"private-host-password", response.data)

    def test_password_change_delegates_verification_and_clears_session(self):
        self.sign_in()
        response = self.write("POST", "/api/auth/password", {"current_password": "old-password-example", "new_password": "new-password-example"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.change_password.call_args.args[:3], (TOKEN, "old-password-example", "new-password-example"))
        with self.client.session_transaction() as cookie:
            self.assertEqual(dict(cookie), {})

    def test_failed_password_change_does_not_clear_session(self):
        self.sign_in()
        self.store.change_password.side_effect = AuthError("原密码不正确。", 400)
        response = self.write("POST", "/api/auth/password", {"current_password": "wrong", "new_password": "new-password-example"})
        self.assertEqual(response.status_code, 400)
        with self.client.session_transaction() as cookie:
            self.assertEqual(cookie["token"], TOKEN)

    def test_normal_user_cannot_call_admin_routes(self):
        self.sign_in()
        for method, path in (
            ("GET", "/admin"), ("GET", "/api/admin/users"), ("GET", "/api/admin/audit"),
            ("POST", "/api/admin/users"), ("PATCH", "/api/admin/users/7"), ("DELETE", "/api/admin/users/7"),
        ):
            with self.subTest(method=method, path=path):
                response = self.write(method, path, {})
                self.assertEqual(response.status_code, 403)
        self.store.list_users.assert_not_called()
        self.store.list_audit.assert_not_called()
        self.store.create_user.assert_not_called()
        self.store.set_user_status.assert_not_called()
        self.assertTrue(any(call.args[1] == "security.access_denied" for call in self.store.record.call_args_list))

    def test_admin_routes_use_authenticated_actor_not_submitted_identity(self):
        self.sign_in(ADMIN)
        self.store.create_user.return_value = dict(USER)
        response = self.write("POST", "/api/admin/users", {"username": "new_user", "password": "not-a-real-password", "display_name": "新用户", "role": "user", "actor_id": 9999})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.store.create_user.call_args.args[:5], (ADMIN["id"], "new_user", "not-a-real-password", "新用户", "user"))
        self.store.set_user_status.return_value = dict(USER, status="frozen")
        response = self.write("PATCH", "/api/admin/users/12", {"status": "frozen", "actor_id": 9999})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.set_user_status.call_args.args[:3], (ADMIN["id"], 12, "frozen"))
        response = self.write("DELETE", "/api/admin/users/12", {"actor_id": 9999})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.set_user_status.call_args.args[:3], (ADMIN["id"], 12, "deleted"))

    def test_admin_status_rejects_unrecognized_transition(self):
        self.sign_in(ADMIN)
        for status in ("deleted", "admin", "", None, [], {}):
            with self.subTest(status=status):
                response = self.write("PATCH", "/api/admin/users/12", {"status": status})
                self.assertEqual(response.status_code, 400)
        self.store.set_user_status.assert_not_called()

    def test_admin_guard_revalidates_demoted_user(self):
        self.sign_in(ADMIN)
        self.assertEqual(self.client.get("/api/admin/users").status_code, 200)
        self.store.list_users.reset_mock()
        self.store.get_session.return_value = dict(ADMIN, role="user")
        self.assertEqual(self.client.get("/api/admin/users").status_code, 403)
        self.store.list_users.assert_not_called()

    def test_audit_pagination_and_filter_validation(self):
        self.sign_in(ADMIN)
        for query in ({"page": "0"}, {"page": "-1"}, {"page": "no"}, {"page": "100001"}, {"username": "a" * 65}, {"action": "a" * 81}):
            with self.subTest(query=query):
                self.assertEqual(self.client.get("/api/admin/audit", query_string=query).status_code, 400)
        self.store.list_audit.assert_not_called()
        response = self.client.get("/api/admin/audit", query_string={"page": "2", "username": " user_demo ", "action": " images.read "})
        self.assertEqual(response.status_code, 200)
        self.store.list_audit.assert_called_once_with(page=2, username="user_demo", action="images.read")

    def test_client_activity_cannot_forge_actor_source_or_sensitive_actions(self):
        self.sign_in()
        response = self.write("POST", "/api/activity", {"action": "version.create", "details": {"version_name": "test"}, "actor_id": 999, "source": "server", "outcome": "failure"})
        self.assertEqual(response.status_code, 200)
        args, kwargs = self.store.record.call_args
        self.assertEqual(args[0], USER)
        self.assertEqual(args[1], "version.create")
        self.assertEqual(args[3], {"version_name": "test"})
        self.assertEqual(kwargs, {"source": "client"})
        self.store.record.reset_mock()
        for action in ("auth.login", "users.delete", "images.read", "security.access_denied", [], None):
            with self.subTest(action=action):
                self.assertEqual(self.write("POST", "/api/activity", {"action": action}).status_code, 400)
        self.store.record.assert_not_called()

    def test_client_activity_rejects_unbounded_or_secret_details(self):
        self.sign_in()
        for details in ({"password": "never-log-this"}, {"source": "server"}, {"name": "a" * 161}, {"name": {}}, [], {"name": None}):
            with self.subTest(details=details):
                response = self.write("POST", "/api/activity", {"action": "version.create", "details": details})
                self.assertEqual(response.status_code, 400)
        self.store.record.assert_not_called()

    def test_successful_image_reads_have_server_side_audit_without_image_urls(self):
        self.sign_in()
        with patch.object(server, "image_payload", return_value={"images": [], "count": 0}) as payload:
            response = self.client.get("/api/images?skc=ABC")
        self.assertEqual(response.status_code, 200)
        payload.assert_called_once()
        args, kwargs = self.store.record.call_args
        self.assertEqual(args[0], USER)
        self.assertEqual(args[1], "images.read")
        self.assertEqual(args[3], {"skc": "ABC", "http_status": 200})
        self.assertEqual(kwargs["outcome"], "success")

    def test_audit_write_failure_does_not_release_business_response_or_secret(self):
        self.sign_in()
        self.store.record.side_effect = RuntimeError("secret-password-or-db-address")
        with patch.object(server, "image_payload", return_value={"images": ["sensitive-image-url"]}):
            response = self.client.get("/api/images?skc=ABC")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn(b"sensitive-image-url", response.data)
        self.assertNotIn(b"secret-password-or-db-address", response.data)
        self.assert_security_headers(response)

    def test_cross_site_writes_are_denied_even_with_valid_cookie_and_csrf(self):
        self.sign_in()
        for headers in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            response = self.write("POST", "/api/auth/logout", headers=headers)
            self.assertEqual(response.status_code, 403)
        self.store.logout.assert_not_called()

    def test_untrusted_proxy_headers_never_control_audit_ip(self):
        self.sign_in()
        response = self.write("POST", "/api/activity", {"action": "config.export"}, headers={"X-Real-IP": "198.51.100.9", "X-Forwarded-For": "198.51.100.8"}, environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.record.call_args.args[2]["ip"], "127.0.0.1")

    def test_only_explicit_proxy_may_supply_valid_x_real_ip(self):
        app = server.create_app({**self.config, "PUBLIC_ORIGIN": "https://images.example.com", "TRUSTED_PROXY_IPS": "127.0.0.1"})
        client = app.test_client()
        self.sign_in(client=client)
        for header, expected in (("198.51.100.9", "198.51.100.9"), ("forged-invalid", "127.0.0.1")):
            response = client.post("/api/activity", json={"action": "config.export"}, headers={"X-CSRF-Token": CSRF, "X-Real-IP": header, "X-Forwarded-For": "198.51.100.8"}, environ_overrides={"REMOTE_ADDR": "127.0.0.1"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.store.record.call_args.args[2]["ip"], expected)

    def test_public_deployment_requires_https_or_explicit_http_and_persistent_long_secret(self):
        with patch.dict(os.environ, {"IMAGE_MANAGER_SECRET_KEY": "", "IMAGE_MANAGER_ALLOW_INSECURE_HTTP": ""}):
            for update in (
                {"PUBLIC_ORIGIN": "http://images.example.com"},
                {"PUBLIC_ORIGIN": "https://images.example.com", "SECRET_KEY": ""},
                {"PUBLIC_ORIGIN": "https://images.example.com", "SECRET_KEY": "short"},
                {"PUBLIC_ORIGIN": "http://images.example.com", "ALLOW_INSECURE_HTTP": True, "SECRET_KEY": ""},
                {"PUBLIC_ORIGIN": "http://images.example.com", "ALLOW_INSECURE_HTTP": True, "SECRET_KEY": "short"},
            ):
                with self.subTest(update=update), self.assertRaises(ValueError):
                    server.create_app({**self.config, **update})
        self.database.assert_not_called()

    def test_public_session_cookie_is_secure_even_behind_http_reverse_proxy(self):
        for allow_http in (False, True):
            with self.subTest(allow_http=allow_http):
                app = server.create_app({**self.config, "PUBLIC_ORIGIN": "https://images.example.com", "ALLOW_INSECURE_HTTP": allow_http})
                response = app.test_client().get("/api/auth/session", headers={"Host": "images.example.com", "Origin": "https://images.example.com"})
                self.assertEqual(response.status_code, 200)
                cookie = response.headers["Set-Cookie"]
                for attribute in ("Secure", "HttpOnly", "SameSite=Lax"):
                    self.assertIn(attribute, cookie)
                self.assertIn("max-age=", response.headers["Strict-Transport-Security"])

    def test_public_http_rejects_unset_or_false_like_opt_in(self):
        for value in ("", "0", "false", "False", "true", "yes"):
            with self.subTest(environment=value), patch.dict(os.environ, {"IMAGE_MANAGER_ALLOW_INSECURE_HTTP": value}):
                with self.assertRaises(ValueError):
                    server.create_app({**self.config, "PUBLIC_ORIGIN": "http://images.example.com:8765"})
        with patch.dict(os.environ, {"IMAGE_MANAGER_ALLOW_INSECURE_HTTP": ""}):
            for value in (False, "0", "false"):
                with self.subTest(config=value), self.assertRaises(ValueError):
                    server.create_app({**self.config, "PUBLIC_ORIGIN": "http://images.example.com:8765", "ALLOW_INSECURE_HTTP": value})
        self.database.assert_not_called()

    def test_public_http_opt_in_by_config_or_environment_has_usable_protected_cookie(self):
        origin = "http://192.0.2.10:8765"
        for update, environment in (({"ALLOW_INSECURE_HTTP": True}, ""), ({}, "1")):
            with self.subTest(update=update, environment=environment), patch.dict(os.environ, {"IMAGE_MANAGER_ALLOW_INSECURE_HTTP": environment}):
                app = server.create_app({**self.config, "PUBLIC_ORIGIN": origin, "TRUSTED_HOSTS": ["192.0.2.10"], **update})
                response = app.test_client().get("/api/auth/session", base_url=origin, environ_overrides={"REMOTE_ADDR": "198.51.100.7"})
                self.assertEqual(response.status_code, 200)
                self.assertIsNone(response.json["user"])
                self.assertGreaterEqual(len(response.json["csrf_token"]), 32)
                cookie = response.headers["Set-Cookie"]
                self.assertIn("HttpOnly", cookie)
                self.assertIn("SameSite=Lax", cookie)
                self.assertNotIn("Secure", cookie)
                self.assertNotIn("Strict-Transport-Security", response.headers)
                self.assert_security_headers(response)
        self.database.assert_not_called()
        self.store.get_session.assert_not_called()

    def test_public_http_keeps_login_csrf_cross_site_and_admin_boundaries(self):
        origin = "http://192.0.2.10:8765"
        app = server.create_app({**self.config, "PUBLIC_ORIGIN": origin, "TRUSTED_HOSTS": ["192.0.2.10"], "ALLOW_INSECURE_HTTP": True})
        client = app.test_client()
        with patch.object(server, "read_rows") as rows:
            response = client.get("/api/images?skc=ABC", base_url=origin)
            self.assertEqual(response.status_code, 401)
            rows.assert_not_called()
        response = client.post("/api/auth/login", base_url=origin, json={})
        self.assertEqual(response.status_code, 403)
        self.store.login.assert_not_called()

        before = client.get("/api/auth/session", base_url=origin).json["csrf_token"]
        self.store.login.return_value = {"user": dict(USER), "token": "http-test-server-session-token"}
        response = client.post("/api/auth/login", base_url=origin, json={"username": USER["username"], "password": "not-a-real-password"}, headers={"Origin": origin, "X-CSRF-Token": before})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["user"], USER)
        self.assertNotEqual(response.json["csrf_token"], before)
        self.assertNotIn("token", response.json)
        cookie = response.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("Secure", cookie)
        self.assertNotIn("Strict-Transport-Security", response.headers)
        self.store.get_session.return_value = dict(USER)

        after = response.json["csrf_token"]
        for headers in ({}, {"X-CSRF-Token": "wrong"}, {"X-CSRF-Token": after, "Origin": "https://evil.example"}, {"X-CSRF-Token": after, "Sec-Fetch-Site": "cross-site"}):
            with self.subTest(headers=headers):
                response = client.post("/api/auth/logout", base_url=origin, headers=headers)
                self.assertEqual(response.status_code, 403)
        self.store.logout.assert_not_called()
        response = client.get("/api/admin/users", base_url=origin)
        self.assertEqual(response.status_code, 403)
        self.store.list_users.assert_not_called()
        response = client.post("/api/activity", base_url=origin, json={"action": "config.export"}, headers={"Origin": origin, "X-CSRF-Token": after})
        self.assertEqual(response.status_code, 200)
        self.store.get_session.assert_called_with("http-test-server-session-token")
        self.assertEqual(self.store.record.call_args.args[0], USER)
        response = client.post("/api/auth/logout", base_url=origin, headers={"Origin": origin, "X-CSRF-Token": after})
        self.assertEqual(response.status_code, 200)
        self.store.logout.assert_called_once()
        self.assertEqual(self.store.logout.call_args.args[0], "http-test-server-session-token")
        self.database.assert_not_called()

    def test_local_configuration_rejects_remote_host(self):
        response = self.client.get("/api/auth/session", headers={"Host": "images.example.com"})
        self.assertEqual(response.status_code, 400)
        self.store.get_session.assert_not_called()

    def test_local_configuration_rejects_remote_ipv6_host_and_network_peer(self):
        app = server.create_app({**self.config, "TRUSTED_HOSTS": ["localhost", "127.0.0.1", "[::1]", "[2001:db8::1]"]})
        client = app.test_client()
        response = client.get("/api/auth/session", headers={"Host": "[2001:db8::1]"})
        self.assertEqual(response.status_code, 400)
        response = client.get("/api/auth/session", headers={"Host": "127.0.0.1"}, environ_overrides={"REMOTE_ADDR": "198.51.100.7"})
        self.assertEqual(response.status_code, 400)

    def test_rate_limit_response_has_retry_after(self):
        csrf = self.client.get("/api/auth/session").json["csrf_token"]
        self.store.login.side_effect = AuthError("登录尝试过于频繁。", 429)
        response = self.client.post("/api/auth/login", json={}, headers={"X-CSRF-Token": csrf})
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["Retry-After"], "900")

    def test_store_failures_never_expose_exception_text(self):
        self.sign_in()
        for error, expected in ((psycopg2.OperationalError("secret-password-host"), 503), (RuntimeError("secret-password-host"), 500)):
            with self.subTest(error=type(error).__name__):
                self.store.get_session.side_effect = error
                response = self.client.get("/api/auth/session")
                self.assertEqual(response.status_code, expected)
                self.assertNotIn(b"secret-password-host", response.data)
                self.assert_security_headers(response)


if __name__ == "__main__":
    unittest.main()

"""账号存储的离线契约测试；合成游标，不连接数据库、不执行 DDL。"""

from contextlib import contextmanager
import unittest
from unittest.mock import patch

from werkzeug.security import check_password_hash, generate_password_hash

import image_version_manager.image_manager_auth as auth


class ScriptedCursor:
    def __init__(self, rows, fail_audit=False):
        self.rows = list(rows)
        self.statements = []
        self.fail_audit = fail_audit

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if self.fail_audit and "INSERT INTO public.image_manager_audit_log" in sql:
            raise RuntimeError("synthetic audit failure")

    def fetchone(self):
        return self.rows.pop(0)


class ScriptedStore(auth.AuthStore):
    def __init__(self, rows, fail_audit=False):
        self.cursor = ScriptedCursor(rows, fail_audit)
        self.committed = False
        self.rolled_back = False

    @contextmanager
    def _transaction(self):
        try:
            yield self.cursor
        except Exception:
            self.rolled_back = True
            raise
        else:
            self.committed = True

    def statements_containing(self, text):
        return [(sql, params) for sql, params in self.cursor.statements if text in sql]

    def audit_actions(self):
        return [params[2] for sql, params in self.statements_containing("INSERT INTO public.image_manager_audit_log")]


class AuthStoreTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.password = "long-test-password"
        cls.password_hash = generate_password_hash(cls.password, method="scrypt")

    def user(self, user_id=1, role="admin", status="active"):
        return {"id": user_id, "username": "admin" if user_id == 1 else "other",
                "display_name": "Test", "role": role, "status": status,
                "password_hash": self.password_hash}

    def assert_auth_error(self, status, callback):
        with self.assertRaises(auth.AuthError) as caught:
            callback()
        self.assertEqual(caught.exception.status, status)

    def test_username_and_password_validation(self):
        self.assertEqual(auth.normalize_username(" Alice.User "), "alice.user")
        for value in ("a", "with space", "x" * 65, "<script>", None):
            self.assert_auth_error(400, lambda value=value: auth.normalize_username(value))
        for value in ("short", "x" * 129, None):
            self.assert_auth_error(400, lambda value=value: auth.validate_password(value))

    def test_details_do_not_include_credentials_or_image_urls(self):
        details = auth._safe_details({"password": "secret", "token": "secret", "url": "https://example.invalid",
                                      "skc": "AR1", "name": "https://example.invalid/signed?token=secret",
                                      "q": "AR", "http_status": 200})
        self.assertEqual(details, {"skc": "AR1", "name": "[URL omitted]", "q": "AR", "http_status": 200})

    def test_failed_login_commits_failure_audit_before_raising(self):
        store = ScriptedStore([{"user_failures": 0, "ip_failures": 0}, None])
        self.assert_auth_error(401, lambda: store.login("unknown", self.password, {"ip": "127.0.0.1"}))
        self.assertTrue(store.committed)
        self.assertFalse(store.rolled_back)
        self.assertEqual(store.audit_actions(), ["auth.login_failure"])

    def test_throttled_login_commits_audit_without_password_hash_work(self):
        for counts in ({"user_failures": 5, "ip_failures": 0}, {"user_failures": 0, "ip_failures": 20}):
            store = ScriptedStore([counts])
            with patch.object(auth, "check_password_hash") as check:
                self.assert_auth_error(429, lambda: store.login("admin", self.password, {"ip": "127.0.0.1"}))
                check.assert_not_called()
            self.assertTrue(store.committed)
            self.assertEqual(store.audit_actions(), ["auth.login_throttled"])

    def test_login_stores_only_hash_of_session_token(self):
        store = ScriptedStore([{"user_failures": 0, "ip_failures": 0}, self.user()])
        result = store.login("admin", self.password, {"ip": "127.0.0.1"})
        self.assertNotIn("password_hash", result["user"])
        sql, params = store.statements_containing("INSERT INTO public.image_manager_sessions")[0]
        self.assertEqual(params[0], auth.token_hash(result["token"]))
        self.assertNotEqual(params[0], result["token"])
        self.assertIn("INTERVAL '8 hours'", sql)
        self.assertEqual(store.audit_actions(), ["auth.login"])

    def test_frozen_user_cannot_login(self):
        store = ScriptedStore([{"user_failures": 0, "ip_failures": 0}, self.user(status="frozen")])
        self.assert_auth_error(401, lambda: store.login("admin", self.password, {}))
        self.assertFalse(store.statements_containing("INSERT INTO public.image_manager_sessions"))

    def test_session_query_requires_active_user_and_unexpired_session(self):
        store = ScriptedStore([self.user()])
        user = store.get_session("x" * 64)
        self.assertNotIn("password_hash", user)
        sql, _ = store.statements_containing("JOIN public.image_manager_users")[0]
        self.assertIn("expires_at > NOW()", sql)
        self.assertIn("u.status = 'active'", sql)

    def test_self_freeze_and_delete_are_rejected(self):
        for status in ("frozen", "deleted"):
            store = ScriptedStore([self.user(), self.user()])
            self.assert_auth_error(409, lambda: store.set_user_status(1, 1, status, {}))
            self.assertFalse(store.statements_containing("UPDATE public.image_manager_users"))

    def test_last_active_admin_is_protected(self):
        store = ScriptedStore([self.user(), self.user(2), {"count": 1}])
        self.assert_auth_error(409, lambda: store.set_user_status(1, 2, "frozen", {}))
        self.assertFalse(store.statements_containing("UPDATE public.image_manager_users"))

    def test_freeze_and_delete_revoke_all_sessions_and_audit_in_same_transaction(self):
        for status in ("frozen", "deleted"):
            store = ScriptedStore([self.user(), self.user(2, role="user"), self.user(2, role="user", status=status)])
            result = store.set_user_status(1, 2, status, {})
            self.assertEqual(result["status"], status)
            self.assertEqual(store.statements_containing("DELETE FROM public.image_manager_sessions")[0][1], (2,))
            self.assertTrue(store.committed)
            self.assertEqual(len(store.audit_actions()), 1)

    def test_audit_failure_rolls_back_user_change(self):
        store = ScriptedStore([self.user(), self.user(2, role="user"), self.user(2, role="user", status="frozen")], fail_audit=True)
        with self.assertRaises(RuntimeError):
            store.set_user_status(1, 2, "frozen", {})
        self.assertTrue(store.rolled_back)
        self.assertFalse(store.committed)

    def test_bad_role_or_status_json_type_returns_validation_error(self):
        store = ScriptedStore([])
        self.assert_auth_error(400, lambda: store.create_user(1, "valid", self.password, "Name", [], {}))
        self.assert_auth_error(400, lambda: store.set_user_status(1, 2, [], {}))

    def test_bootstrap_cannot_bypass_existing_users(self):
        store = ScriptedStore([{"id": 1}])
        self.assert_auth_error(409, lambda: store.bootstrap_admin("root", self.password))
        self.assertFalse(store.statements_containing("INSERT INTO public.image_manager_users"))

    def test_password_change_failure_is_committed_and_throttled(self):
        rows = [{"user_id": 1}, self.user(), {"user_id": 1}, {"count": 0}]
        store = ScriptedStore(rows)
        self.assert_auth_error(400, lambda: store.change_password("x" * 64, "wrong-old-password", "new-long-password", {}))
        self.assertTrue(store.committed)
        self.assertEqual(store.audit_actions(), ["auth.password_change_failure"])
        self.assertFalse(store.statements_containing("UPDATE public.image_manager_users"))
        store = ScriptedStore([{"user_id": 1}, self.user(), {"user_id": 1}, {"count": 5}])
        with patch.object(auth, "check_password_hash") as check, patch.object(auth, "generate_password_hash") as generate:
            self.assert_auth_error(429, lambda: store.change_password("x" * 64, self.password, "new-long-password", {}))
            check.assert_not_called()
            generate.assert_not_called()
        self.assertTrue(store.committed)

    def test_password_change_hashes_and_revokes_all_sessions(self):
        store = ScriptedStore([{"user_id": 1}, self.user(), {"user_id": 1}, {"count": 0}])
        store.change_password("x" * 64, self.password, "new-long-password", {})
        _, params = store.statements_containing("SET password_hash = %s")[0]
        self.assertTrue(params[0].startswith("scrypt:"))
        self.assertTrue(check_password_hash(params[0], "new-long-password"))
        self.assertEqual(store.statements_containing("DELETE FROM public.image_manager_sessions")[0][1], (1,))
        self.assertEqual(store.audit_actions(), ["auth.password_change"])
        self.assertTrue(store.committed)


if __name__ == "__main__":
    unittest.main()

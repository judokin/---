"""共享版本的离线验证和事务契约测试，不连接真实数据库。"""

from contextlib import contextmanager
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from image_version_manager.image_manager_auth import AuthError, token_hash
from image_version_manager.image_manager_versions import MATERIALS, PLATFORMS, SLOTS, VersionStore, snapshot, validate_versions


TOKEN = "synthetic-valid-session-token-1234567890"
ACTOR = {"id": 42, "username": "ordinary-user", "status": "active", "role": "user", "permissions": ["images.view", "images.edit"]}


def versions_fixture():
    return [{"platform": platform, "material": material, "id": f"{material}-v1",
             "name": "默认版", "description": "", "enabled": True,
             "groups": [{"label": "2X3", "sizes": ["2X3"], "rules": {
                 slot: {"primary": "留空", "alternatives": [], "type": "不写入"} for slot in SLOTS}}]}
            for platform in PLATFORMS for material in MATERIALS]


def rows_fixture(versions=None):
    rows, counts = [], {}
    for index, version in enumerate(versions if versions is not None else versions_fixture()):
        scope = (version["platform"], version["material"])
        position = counts.get(scope, 0)
        counts[scope] = position + 1
        rows.append({"id": index + 1, "platform": version["platform"],
                     "material_direction": MATERIALS[version["material"]], "version_key": version["id"],
                     "version_name": version["name"], "description": version["description"],
                     "is_enabled": version["enabled"], "rules_schema_version": 1,
                     "rules_config": {"slot_order": list(SLOTS), "groups": deepcopy(version["groups"]), "version_order": position},
                     "revision": 1, "updated_at": "2026-09-09T00:00:00+00:00"})
    return rows


class Cursor:
    def __init__(self, before, after=None, actor=ACTOR, valid_session=True, fail_audit=False):
        self.ones = [deepcopy(actor), {"user_id": 42} if valid_session else None]
        self.lists = [deepcopy(before), deepcopy(before if after is None else after)]
        self.statements, self.fail_audit = [], fail_audit

    def execute(self, sql, params=None):
        self.statements.append((sql, params))
        if self.fail_audit and "INSERT INTO public.image_manager_audit_log" in sql:
            raise RuntimeError("synthetic audit failure")

    def fetchone(self):
        return self.ones.pop(0)

    def fetchall(self):
        return self.lists.pop(0)


class Store(VersionStore):
    def __init__(self, before, after=None, **kwargs):
        self.cursor = Cursor(before, after, **kwargs)
        self.committed = self.rolled_back = False

    @contextmanager
    def _transaction(self):
        try:
            yield self.cursor
        except Exception:
            self.rolled_back = True
            raise
        else:
            self.committed = True

    def statements(self, term):
        return [(sql, params) for sql, params in self.cursor.statements if term in sql]


class VersionValidationTests(unittest.TestCase):
    def rejected(self, data, status=400):
        with self.assertRaises(AuthError) as error:
            validate_versions(data)
        self.assertEqual(error.exception.status, status)

    def test_valid_configuration_and_size_normalization_preserve_source(self):
        data = versions_fixture()
        group = data[0]["groups"][0]
        group["sizes"] = [" 2 × 3 "]
        group["rules"][SLOTS[0]]["source"] = {"material": "印花地毯", "size": " 5x7 ", "slot": SLOTS[1]}
        result = validate_versions(data)
        self.assertEqual(result[0]["groups"][0]["sizes"], ["2X3"])
        self.assertEqual(result[0]["groups"][0]["rules"][SLOTS[0]]["source"], {"material": "印花地毯", "size": "5X7", "slot": SLOTS[1]})
        self.assertEqual(group["sizes"], [" 2 × 3 "])  # not mutated

    def test_full_scope_duplicate_identity_and_enabled_uniqueness(self):
        self.rejected(versions_fixture()[:-1])
        data = versions_fixture()
        data.append(deepcopy(data[0]))
        self.rejected(data)
        data[-1]["id"] = "another-version"
        self.rejected(data)
        data[-1]["enabled"] = False
        self.assertEqual(len(validate_versions(data)), 10)

    def test_bad_fields_types_and_rule_shapes(self):
        for key, value in (("name", ""), ("name", "x" * 41), ("name", "a\nb"),
                           ("enabled", 1), ("platform", []), ("material", {}),
                           ("groups", []), ("actor_id", 99)):
            with self.subTest(key=key, value=value):
                data = versions_fixture()
                data[0][key] = value
                self.rejected(data)
        for field, value in (("primary", {}), ("alternatives", ["x"] * 31), ("source", []),
                             ("source", {"material": [], "slot": SLOTS[0], "size": "2X3"}),
                             ("source", {"material": "印花地毯", "slot": [], "size": "2X3"})):
            data = versions_fixture()
            data[0]["groups"][0]["rules"][SLOTS[0]][field] = value
            self.rejected(data)
        data = versions_fixture()
        del data[0]["groups"][0]["rules"][SLOTS[0]]
        self.rejected(data)
        data = versions_fixture()
        data[0]["groups"].append(deepcopy(data[0]["groups"][0]))
        self.rejected(data)

    def test_payload_size_bound(self):
        data = versions_fixture()
        data[0]["description"] = "x" * 1_000_001
        self.rejected(data, 413)

    def test_snapshot_preserves_order_and_hash_catches_every_change(self):
        rows = rows_fixture()
        before = snapshot(rows)
        self.assertEqual(len(before["versions"]), 9)
        self.assertEqual(len(before["revision"]), 64)
        for field, value in (("id", 999), ("revision", 2), ("version_name", "new name")):
            changed = deepcopy(rows)
            changed[0][field] = value
            self.assertNotEqual(snapshot(changed)["revision"], before["revision"])
        self.assertNotEqual(snapshot([])["revision"], before["revision"])

    def test_snapshot_rejects_partial_or_incompatible_db_instead_of_filling_defaults(self):
        for rows in (rows_fixture()[:-1], rows_fixture()):
            if len(rows) == 9:
                rows[0]["rules_schema_version"] = 99
            with self.assertRaises(AuthError) as error:
                snapshot(rows)
            self.assertEqual(error.exception.status, 503)

    @unittest.skipUnless(shutil.which("node"), "Node.js is required for actual page defaults")
    def test_actual_html_defaults_pass_server_validation(self):
        root = Path(__file__).resolve().parents[1]
        script = """const fs=require('fs'),vm=require('vm'); const html=fs.readFileSync('image_version_manager.html','utf8');
        const code=html.match(/<script>([\\s\\S]*?)<\\/script>/)[1].split('    let state, currentUser')[0];
        process.stdout.write(vm.runInNewContext(code+'JSON.stringify(versionsFromState(initialState()))'));"""
        output = subprocess.check_output(["node", "-e", script], cwd=root)
        versions = json.loads(output.decode("utf-8"))
        self.assertEqual(validate_versions(versions), versions)


class VersionTransactionTests(unittest.TestCase):
    def payload(self, before, versions=None, action="version.rename"):
        return {"revision": snapshot(before)["revision"], "versions": versions or versions_fixture(), "action": action}

    def test_read_uses_active_user_session_locks_and_server_audit(self):
        store = Store(rows_fixture())
        result = store.read(42, TOKEN, {})
        self.assertTrue(store.committed)
        self.assertEqual(len(result["versions"]), 9)
        session_sql, params = store.statements("FROM public.image_manager_sessions")[0]
        self.assertIn("FOR SHARE", session_sql)
        self.assertIn("expires_at > NOW()", session_sql)
        self.assertEqual(params, (token_hash(TOKEN), 42))
        audit = store.statements("INSERT INTO public.image_manager_audit_log")[0][1]
        self.assertEqual(audit[:5], (42, "ordinary-user", "versions.read", "success", "server"))

    def test_init_writes_all_rows_and_logs_atomically(self):
        store = Store([], rows_fixture())
        result = store.write(42, TOKEN, self.payload([], action="config.initialize"), {})
        self.assertTrue(store.committed)
        self.assertEqual(len(store.statements("INSERT INTO public.listing_image_versions")), 9)
        self.assertEqual(len(store.statements("INSERT INTO public.image_manager_audit_log")), 10)
        self.assertEqual(result, snapshot(rows_fixture()))

    def test_empty_read_does_not_initialize(self):
        store = Store([])
        self.assertEqual(store.read(42, TOKEN, {})["versions"], [])
        self.assertFalse(store.statements("INSERT INTO public.listing_image_versions"))

    def test_conflict_and_invalid_init_state_rollback_without_changes(self):
        for rows, body in ((rows_fixture(), self.payload([], action="config.initialize")),
                           (rows_fixture(), self.payload(rows_fixture(), action="config.initialize")),
                           ([], self.payload([]))):
            store = Store(rows)
            with self.assertRaises(AuthError) as error:
                store.write(42, TOKEN, body, {})
            self.assertEqual(error.exception.status, 409)
            self.assertTrue(store.rolled_back)
            self.assertFalse(store.statements("UPDATE public.listing_image_versions"))
            self.assertFalse(store.statements("INSERT INTO public.listing_image_versions"))

    def test_revoked_frozen_or_invalid_session_cannot_read_or_write(self):
        for kwargs in ({"actor": None}, {"actor": dict(ACTOR, status="frozen")}, {"valid_session": False}):
            for method in ("read", "write"):
                store = Store(rows_fixture(), **kwargs)
                with self.assertRaises(AuthError) as error:
                    if method == "read":
                        store.read(42, TOKEN, {})
                    else:
                        store.write(42, TOKEN, self.payload(rows_fixture()), {})
                self.assertEqual(error.exception.status, 401)
                self.assertFalse(store.committed)
                self.assertFalse(store.statements("SELECT id, platform"))
        with self.assertRaises(AuthError):
            Store([]).read(42, "short", {})

    def test_rename_updates_only_changed_version_and_logs_names_from_server(self):
        before = rows_fixture()
        changed = versions_fixture()
        changed[0]["name"] = "已改名"
        store = Store(before, rows_fixture(changed))
        store.write(42, TOKEN, self.payload(before, changed), {})
        updates = store.statements("UPDATE public.listing_image_versions")
        self.assertEqual(len(updates), 1)
        self.assertEqual(updates[0][1][-1], before[0]["id"])
        audit = store.statements("INSERT INTO public.image_manager_audit_log")[0][1]
        self.assertEqual(audit[2], "version.rename")
        self.assertEqual(audit[7].adapted["previous_name"], "默认版")
        self.assertEqual(audit[7].adapted["version_name"], "已改名")

    def test_enable_disables_outgoing_before_inserting_new_active_version(self):
        before = rows_fixture()
        changed = versions_fixture()
        extra = deepcopy(changed[0])
        extra["id"] = "new-first-enabled"
        changed[0]["enabled"] = False
        changed.insert(0, extra)
        store = Store(before, rows_fixture(changed))
        store.write(42, TOKEN, self.payload(before, changed, "version.enable"), {})
        statements = [sql for sql, _ in store.cursor.statements]
        disable_index = next(i for i, sql in enumerate(statements) if "SET is_enabled = false" in sql)
        insert_index = next(i for i, sql in enumerate(statements) if "INSERT INTO public.listing_image_versions" in sql)
        lock_index = next(i for i, sql in enumerate(statements) if "LOCK TABLE" in sql)
        self.assertLess(lock_index, disable_index)
        self.assertLess(disable_index, insert_index)

    def test_audit_failure_rolls_back_version_changes(self):
        changed = versions_fixture()
        changed[0]["name"] = "不能提交"
        store = Store(rows_fixture(), fail_audit=True)
        with self.assertRaisesRegex(RuntimeError, "audit failure"):
            store.write(42, TOKEN, self.payload(rows_fixture(), changed), {})
        self.assertTrue(store.statements("UPDATE public.listing_image_versions"))
        self.assertTrue(store.rolled_back)
        self.assertFalse(store.committed)


if __name__ == "__main__":
    unittest.main()

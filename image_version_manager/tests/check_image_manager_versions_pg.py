"""显式运行的 PostgreSQL 临时表集成检查：不写入任何 public 业务表。

python -B tests/check_image_manager_versions_pg.py [--pg-config path]
所有测试表、触发器与模拟会话都在本连接的 pg_temp 中，断开即删除。
"""

import argparse
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg2
from psycopg2.extras import RealDictCursor

from image_version_manager.image_manager_auth import AuthError, token_hash
from image_version_manager.image_manager_versions import VersionStore
from pg_set_excel_by_skc_size import DEFAULT_PG_CONFIG_PATH, load_pg_config
from image_version_manager.tests.test_image_manager_versions import TOKEN, versions_fixture


class TemporaryCursor:
    def __init__(self, cursor, fail_audit=False):
        self.cursor, self.fail_audit = cursor, fail_audit

    def execute(self, sql, params=None):
        if self.fail_audit and "INSERT INTO public.image_manager_audit_log" in sql:
            raise RuntimeError("synthetic audit failure")
        # Run the production SQL verbatim except for its schema. Never forward
        # writes to permanent application tables, even after the test fails.
        self.cursor.execute(sql.replace("public.", "pg_temp."), params)

    def fetchone(self):
        return self.cursor.fetchone()

    def fetchall(self):
        return self.cursor.fetchall()


class TemporaryStore(VersionStore):
    def __init__(self, connection):
        self.connection, self.fail_audit = connection, False

    @contextmanager
    def _transaction(self):
        with self.connection:
            with self.connection.cursor(cursor_factory=RealDictCursor) as cursor:
                cursor.execute("SET LOCAL statement_timeout = '10s'")
                yield TemporaryCursor(cursor, self.fail_audit)


def check(config_path):
    connection = psycopg2.connect(**load_pg_config(config_path))
    try:
        with connection:
            with connection.cursor() as cursor:
                schema = (Path(__file__).resolve().parents[1] / "sql/create_listing_image_versions.sql").read_text(encoding="utf-8")
                schema = schema.replace("public.", "pg_temp.").replace("BEGIN;", "").replace("COMMIT;", "")
                cursor.execute(schema)
                cursor.execute("""
                    CREATE TEMP TABLE image_manager_users (id bigint PRIMARY KEY, username text, status text);
                    CREATE TEMP TABLE image_manager_sessions (token_hash text, user_id bigint, expires_at timestamptz);
                    CREATE TEMP TABLE image_manager_audit_log (
                        actor_user_id bigint, actor_username text, action text, outcome text, source text,
                        target_type text, target_id text, details jsonb, client_ip inet,
                        user_agent text, request_method text, request_path text);
                    INSERT INTO pg_temp.image_manager_users VALUES (42, 'synthetic-user', 'active');
                """)
                cursor.execute("INSERT INTO pg_temp.image_manager_sessions VALUES (%s, 42, NOW() + INTERVAL '1 hour')", (token_hash(TOKEN),))
        store = TemporaryStore(connection)
        empty = store.read(42, TOKEN, {})
        assert empty["versions"] == []
        data = versions_fixture()
        first = store.write(42, TOKEN, {"revision": empty["revision"], "versions": data, "action": "config.initialize"}, {})
        assert len(first["versions"]) == 9
        assert store.read(42, TOKEN, {}) == first

        data[0]["name"] = "真实 PostgreSQL 临时表改名"
        data[0]["groups"][0]["rules"]["主图片 URL"] = {
            "primary": "测试图片", "alternatives": ["备选图片"], "type": "文件名",
            "source": {"material": "印花地毯", "size": "2X3", "slot": "其他图片 URL1"}}
        second = store.write(42, TOKEN, {"revision": first["revision"], "versions": data, "action": "version.reorder"}, {})
        assert second["revision"] != first["revision"]
        target = next(v for v in second["versions"] if v["platform"] == "amazon" and v["material"] == "rug")
        assert target["groups"] == data[0]["groups"]
        try:
            store.write(42, TOKEN, {"revision": first["revision"], "versions": data, "action": "version.rename"}, {})
            raise AssertionError("stale revision was accepted")
        except AuthError as error:
            assert error.status == 409

        copy = deepcopy(data[0])
        copy["id"] = "new-enabled-version"
        data[0]["enabled"] = False
        data.insert(0, copy)
        third = store.write(42, TOKEN, {"revision": second["revision"], "versions": data, "action": "version.enable"}, {})
        assert len(third["versions"]) == 10
        assert sum(v["enabled"] for v in third["versions"]) == 9
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT revision FROM pg_temp.listing_image_versions WHERE platform='amazon' AND material_direction='印花地毯' AND version_key='rug-v1'")
                assert cursor.fetchone()[0] >= 3

        store.fail_audit = True
        data[0]["name"] = "审计失败不能保存"
        try:
            store.write(42, TOKEN, {"revision": third["revision"], "versions": data, "action": "version.rename"}, {})
            raise AssertionError("audit failure did not roll back")
        except RuntimeError as error:
            assert str(error) == "synthetic audit failure"
        store.fail_audit = False
        assert store.read(42, TOKEN, {}) == third

        data.pop(0)
        data[0]["enabled"] = True
        fourth = store.write(42, TOKEN, {"revision": third["revision"], "versions": data, "action": "version.delete"}, {})
        assert len(fourth["versions"]) == 9
        with connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT COUNT(*) FROM pg_temp.image_manager_audit_log WHERE source='server'")
                assert cursor.fetchone()[0] >= 18
                cursor.execute("DELETE FROM pg_temp.image_manager_sessions")
        try:
            store.read(42, TOKEN, {})
            raise AssertionError("revoked session was accepted")
        except AuthError as error:
            assert error.status == 401
        print("PASS: PostgreSQL temporary-table initialization, round-trip, JSON source/order, revision trigger, conflict, enable, audit rollback, delete and session revocation.")
    finally:
        connection.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pg-config", type=Path, default=DEFAULT_PG_CONFIG_PATH)
    args = parser.parse_args()
    try:
        check(args.pg_config)
    except Exception as error:
        # Connection failures can contain infrastructure addresses; don't dump
        # their message or traceback into shared logs.
        print(f"FAIL: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)

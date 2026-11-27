"""Flask 迁移回归检查：使用模拟数据库，不访问真实业务数据。"""

import os
from pathlib import Path
import unittest
from unittest.mock import MagicMock, patch

import psycopg2

import image_version_manager_server as server


class FlaskImageManagerTests(unittest.TestCase):
    def setUp(self):
        rules = {slot: {'primary':'留空','alternatives':[],'type':'不写入'} for slot in server.db_rules.IMAGE_COLUMNS}
        rules['主图片 URL'] = {'primary':'5X7户外庭院','alternatives':[],'type':'文件名'}
        rules['样本图片 URL'] = {'primary':'SWATCH','alternatives':[],'type':'文件名'}
        self.enterContext(patch.object(server.db_rules, 'load_enabled_image_version', return_value={'rules_by_size':{size:rules for size in ['5X7','其他','全部尺寸']}}))
        self.auth = MagicMock()
        self.auth.get_session.return_value = {"id": 1, "username": "tester", "role": "admin", "status": "active"}
        self.app = server.create_app({
            "TESTING": True,
            "PG_CONFIG_PATH": Path("test-private.config"),
            "TRUSTED_HOSTS": ["localhost", "127.0.0.1", "images.example.com"],
            "PUBLIC_ORIGIN": "",
            "SECRET_KEY": "tests-only-secret-32-characters-long",
            "AUTH_STORE": self.auth,
        })
        self.client = self.app.test_client()
        with self.client.session_transaction() as session:
            session["token"] = "test-session"
            session["csrf"] = "test-csrf"

    def assert_headers(self, response):
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["X-Frame-Options"], "DENY")

    def test_html_health_and_short_query_do_not_touch_database(self):
        with patch.object(server, "read_rows") as database:
            for path in ("/images", "/image_version_manager.html"):
                with self.client.get(path) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.mimetype, "text/html")
                    self.assertIn(b"skcForm", response.data)
                    self.assert_headers(response)
            response = self.client.get("/api/health")
            self.assertEqual(response.json, {"ok": True, "database": "not_checked", "framework": "flask"})
            self.assertEqual(self.client.get("/api/skcs?q=A").json, {"skcs": []})
            database.assert_not_called()

    def test_validation_and_private_files(self):
        with patch.object(server, "read_rows") as database:
            for route, key in (("/api/images", "skc"), ("/api/skcs", "q")):
                for value in ("", "   ", "A\x00B", "A" * 161):
                    response = self.client.get(route, query_string={key: value})
                    self.assertEqual(response.status_code, 400)
                    self.assertIn("160", response.json["error"])
                    self.assert_headers(response)
                self.assertEqual(self.client.get(route).status_code, 400)
                self.assertEqual(self.client.get(route, query_string=[(key, "ONE"), (key, "TWO")]).status_code, 400)
            for path in ("/pg.config", "/config.py", "/README.md", "/static/pg.config", "/../pg.config", "/%2e%2e/pg.config"):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 404)
                self.assert_headers(response)
            response = self.client.post("/api/images", headers={"X-CSRF-Token": "test-csrf"})
            self.assertEqual(response.status_code, 405)
            self.assertIn("GET", response.headers["Allow"])
            database.assert_not_called()

    def test_host_and_origin_for_local_and_reverse_proxy(self):
        response = self.client.get("/api/health", headers={"Host": "unknown.example"})
        self.assertEqual(response.status_code, 400)
        self.assert_headers(response)
        self.assertEqual(self.client.get("/api/health", headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(self.client.get("/api/health", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
        self.assertEqual(self.client.get("/api/health", headers={"Origin": "http://localhost"}).status_code, 200)
        self.assertEqual(self.client.get("/api/health", headers={"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example", "X-Forwarded-Proto": "https"}).status_code, 403)
        public_app = server.create_app({"PUBLIC_ORIGIN": "https://images.example.com", "TRUSTED_HOSTS": ["images.example.com"],
                                        "SECRET_KEY": "tests-only-secret-32-characters-long", "AUTH_STORE": self.auth})
        response = public_app.test_client().get("/api/health", headers={"Host": "images.example.com", "Origin": "https://images.example.com"})
        self.assertEqual(response.status_code, 200)

    def test_factory_configuration_does_not_connect(self):
        with patch.dict(os.environ, {
            "IMAGE_MANAGER_PG_CONFIG": "private/pg.config",
            "IMAGE_MANAGER_TRUSTED_HOSTS": "images.example.com, localhost",
            "IMAGE_MANAGER_PUBLIC_ORIGIN": "https://images.example.com/",
            "IMAGE_MANAGER_SECRET_KEY": "tests-only-secret-32-characters-long",
        }), patch.object(server, "read_rows") as database:
            app = server.create_app()
            self.assertEqual(app.config["PG_CONFIG_PATH"], server.ROOT / "private/pg.config")
            self.assertEqual(app.config["TRUSTED_HOSTS"], ["images.example.com", "localhost"])
            self.assertEqual(app.config["PUBLIC_ORIGIN"], "https://images.example.com")
            explicit = server.create_app({"PG_CONFIG_PATH": "another.config"})
            self.assertEqual(explicit.config["PG_CONFIG_PATH"], server.ROOT / "another.config")
            database.assert_not_called()

    def test_search_uses_literal_prefix_and_config_path(self):
        with patch.object(server, "read_rows", return_value=[("AR_10%",)]) as database:
            response = self.client.get("/api/skcs", query_string={"q": " AR_10% "})
            self.assertEqual(response.json, {"skcs": ["AR_10%"]})
            path, query, params = database.call_args.args
            self.assertEqual(path, server.ROOT / "test-private.config")
            self.assertEqual(params, ("AR\\_10\\%%",))
            self.assertIn("ILIKE %s", query)
            self.assertNotIn("AR_10", query)

    def test_readonly_query_timeout_and_close_on_failure(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.execute.side_effect = [None, psycopg2.OperationalError("private failure")]
        with patch.object(server.matcher, "load_pg_config", return_value={"connect_timeout": 10}), patch.object(server.psycopg2, "connect", return_value=connection) as connect:
            with self.assertRaises(psycopg2.OperationalError):
                server.read_rows(Path("unused"), "SELECT %s", ("value",))
            connect.assert_called_once_with(connect_timeout=10)
            connection.set_session.assert_called_once_with(readonly=True, autocommit=False)
            cursor.execute.assert_any_call("SET LOCAL statement_timeout = '12s'")
            cursor.execute.assert_any_call("SELECT %s", ("value",))
            connection.close.assert_called_once()

    def test_image_contract_and_sample_fallback(self):
        rows = [
            (1, "TEST", "unused", "https://example.com/TEST-SWATCH.jpg", "特殊", "样本图片"),
            (2, "TEST", "unused", "https://example.com/TEST-5X7户外庭院.jpg", "5X7", "主图片"),
            (3, "TEST", "invalid", "javascript:alert(1)", "5X7", "主图片"),
        ]
        with patch.object(server, "read_rows", return_value=rows) as database:
            response = self.client.get("/api/images", query_string={"skc": " TEST "})
        self.assertEqual(response.status_code, 200)
        self.assert_headers(response)
        data = response.json
        self.assertEqual(data["count"], 2)
        self.assertEqual(data["skc"], "TEST")
        self.assertEqual(data["images"][0]["id"], "1")
        self.assertEqual(database.call_args.args[2], ("TEST",))
        sample = data["images"][0]["url"]
        self.assertEqual(data["matches"]["印花地毯"]["__other__"]["样本图片 URL"], sample)
        self.assertEqual(data["matches"]["仿羊绒厨房垫"]["全部尺寸"]["样本图片 URL"], sample)
        self.assertEqual(data["matches"]["三明治户外垫"]["5X7"]["主图片 URL"], data["images"][1]["url"])

    def test_empty_and_database_errors_do_not_leak_details(self):
        with patch.object(server, "read_rows", return_value=[None] * 2001):
            self.assertEqual(self.client.get("/api/images?skc=TEST").status_code, 400)
        with patch.object(server, "read_rows", return_value=[]):
            response = self.client.get("/api/images?skc=NONE")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["count"], 0)
            self.assertEqual(response.json["images"], [])
        for error, status in ((FileNotFoundError, 400), (ValueError, 400), (psycopg2.OperationalError, 503), (RuntimeError, 500)):
            with patch.object(server, "read_rows", side_effect=error("private-password-or-host")):
                response = self.client.get("/api/images?skc=TEST")
                self.assertEqual(response.status_code, status)
                self.assertNotIn(b"private-password-or-host", response.data)
                self.assert_headers(response)


if __name__ == "__main__":
    unittest.main()

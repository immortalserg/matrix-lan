"""prepare must render one PostgreSQL role and one database for every service."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import install  # noqa: E402


class SingleDatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.runtime = Path(cls.temp.name) / "runtime"
        result = subprocess.run(
            [sys.executable, str(ROOT / "install.py"), "--runtime", str(cls.runtime), "prepare",
             "--host", "localhost", "--port", "19081", "--project", "mltest"],
            capture_output=True, text=True)
        if result.returncode:
            raise AssertionError(result.stderr or result.stdout)
        cls.state = cls.runtime / "state"
        cls.compose = json.loads((cls.runtime / "compose.yaml").read_text())
        cls.settings = json.loads((cls.runtime / "bootstrap.private.json").read_text())
        cls.password = cls.settings["secrets"]["__SECRET_POSTGRES__"]

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def text_files(self):
        for path in self.state.rglob("*"):
            if path.is_file():
                try:
                    yield path, path.read_text(encoding="utf-8")
                except UnicodeDecodeError:
                    continue

    def test_no_per_service_credentials_remain(self):
        self.assertFalse([key for key in self.settings["secrets"] if key.startswith("__SECRET_DB_")])
        for path, text in self.text_files():
            self.assertNotIn("__SECRET_DB_", text, path)
            for uri in re.findall(r"postgres(?:ql)?://([^:/@\s\"']+):", text):
                self.assertEqual(uri, "matrix_lan", f"{path} uses role {uri}")
            for uri in re.findall(r"postgres(?:ql)?://[^@\s\"']+@db:5432/([a-z_]+)", text):
                self.assertEqual(uri, "matrix_lan", f"{path} uses database {uri}")

    def test_database_container_uses_the_single_role_and_c_locale(self):
        db = self.compose["services"]["db"]
        self.assertEqual(db["environment"]["POSTGRES_USER"], "matrix_lan")
        self.assertEqual(db["environment"]["POSTGRES_DB"], "matrix_lan")
        self.assertEqual(db["environment"]["POSTGRES_PASSWORD"], self.password)
        self.assertIn("--locale=C", db["environment"]["POSTGRES_INITDB_ARGS"])
        self.assertIn("matrix_lan", db["healthcheck"]["test"])

    def test_init_sql_creates_schemas_and_tables_but_no_roles_or_databases(self):
        sql = (self.state / "postgres-init.sql").read_text()
        for schema in install.BRIDGE_SCHEMAS:
            self.assertIn(f'CREATE SCHEMA IF NOT EXISTS "{schema}";', sql)
        self.assertIn("matrix_lan_users", sql)
        self.assertNotIn("CREATE ROLE", sql)
        self.assertNotIn("CREATE DATABASE", sql)
        self.assertNotIn("matrix_lan_audit", sql)
        self.assertEqual(sql, install.database_init_sql())

    def test_go_bridges_select_their_own_schema(self):
        for bridge in (*install.GO_BRIDGES, "signal"):
            config = self.state / "unified" / bridge / "config.yaml"
            if not config.is_file():
                continue
            database = json.loads(config.read_text())["database"]
            with self.subTest(bridge=bridge):
                self.assertEqual(database["type"] if bridge in install.UNIFIED_POSTGRES_CANDIDATES else "postgres", "postgres")
                if database["type"] == "postgres":
                    self.assertTrue(database["uri"].endswith(f"&search_path={bridge}"), database["uri"])

    def test_python_bridges_get_one_dsn_and_their_schema(self):
        processes = json.loads((self.state / "unified" / "processes.json").read_text())
        for bridge in install.PYTHON_POSTGRES_CANDIDATES:
            env = processes[bridge]["env"]
            with self.subTest(bridge=bridge):
                self.assertEqual(env["BRIDGE_DB_SCHEMA"], bridge)
                dsns = [env[key] for key in ("BRIDGE_STORAGE_DSN", "BRIDGE_SQL_DSN") if key in env]
                self.assertTrue(dsns)
                for dsn in dsns:
                    self.assertEqual(dsn, install.database_uri({"__SECRET_POSTGRES__": self.password}, "postgresql"))

    def test_synapse_uses_the_public_schema_of_the_same_database(self):
        for homeserver in (self.state / "synapse" / "homeserver.yaml",
                           self.state / "unified" / "synapse" / "homeserver.yaml"):
            args = json.loads(homeserver.read_text())["database"]["args"]
            self.assertEqual((args["user"], args["dbname"], args["password"]), ("matrix_lan", "matrix_lan", self.password))
            self.assertNotIn("database", args)
            self.assertNotIn("search_path", json.dumps(args))

    def test_authorization_and_bridge_manager_share_the_database(self):
        auth = (self.state / "authorization.env").read_text()
        self.assertIn("MATRIX_LAN_DSN=" + install.database_uri({"__SECRET_POSTGRES__": self.password}, "postgresql"), auth)
        manager = (self.state / "unified" / "manager.env").read_text()
        self.assertIn("/matrix_lan?", manager)

    def test_bridges_run_through_build_time_launchers(self):
        processes = json.loads((self.state / "unified" / "processes.json").read_text())
        for bridge in ("whatsapp", "telegram", "facebook", "instagram", "twitter", "linkedin", "signal"):
            self.assertEqual(processes[bridge]["argv"][0], f"/usr/local/bin/bridge-{bridge}")

    def test_compose_has_one_bridge_container_and_no_preview_profile(self):
        services = self.compose["services"]
        self.assertIn("matrix-bridges", services)
        self.assertNotIn("profiles", services["matrix-bridges"])
        self.assertEqual(services["matrix-bridges"]["restart"], "unless-stopped")
        for legacy in ("mautrix-whatsapp", "mautrix-telegram", "matrix-threads", "matrix-imo"):
            self.assertNotIn(legacy, services)

    def test_wechat_native_shares_bridge_network_and_listens_on_loopback(self):
        native = self.compose["services"]["wechat-native"]
        self.assertEqual(native["network_mode"], "service:matrix-bridges")
        self.assertNotIn("networks", native)
        self.assertNotIn("wechat-native", self.compose["services"]["matrix-bridges"].get("depends_on", {}))
        toml = (self.state / "unified" / "wechat-native.toml").read_text()
        self.assertIn('listen = "127.0.0.1:6174"', toml)
        config = json.loads((self.state / "unified" / "wechat" / "config.json").read_text())
        self.assertEqual(config["native_url"], "http://127.0.0.1:6174")


if __name__ == "__main__":
    unittest.main()
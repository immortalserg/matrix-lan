import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "bridges"))
from pg_schema import connection_options, schema_from_env


class SchemaSelectionTests(unittest.TestCase):
    def test_schema_comes_from_environment(self):
        with patch.dict(os.environ, {"BRIDGE_DB_SCHEMA": "whatsapp"}):
            self.assertEqual(schema_from_env(), "whatsapp")
        with patch.dict(os.environ, {"BRIDGE_DB_SCHEMA": ""}):
            self.assertIsNone(schema_from_env())

    def test_invalid_names_are_rejected(self):
        for name in ("Bad", "1abc", "a-b", 'x"; DROP SCHEMA public; --', "a" * 64):
            with self.subTest(name=name):
                with patch.dict(os.environ, {"BRIDGE_DB_SCHEMA": name}):
                    with self.assertRaises(ValueError):
                        schema_from_env()
                with self.assertRaises(ValueError):
                    connection_options(name)

    def test_options_keep_timeouts_and_add_search_path(self):
        self.assertNotIn("search_path", connection_options())
        options = connection_options("threads")
        self.assertIn("statement_timeout", options)
        self.assertTrue(options.endswith("-c search_path=threads"))


if __name__ == "__main__":
    unittest.main()

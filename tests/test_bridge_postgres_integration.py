import os
import sys
from contextlib import closing
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "bridges"))
from storage import DocumentStore, ConflictError
from sql_storage import PostgresConnection

DSN = os.getenv("TEST_POSTGRES_DSN")


@unittest.skipUnless(DSN, "TEST_POSTGRES_DSN not configured")
class PostgreSQLIntegration(unittest.TestCase):
    def test_document_revision(self):
        store = DocumentStore(DSN)
        store.initialize()
        key = uuid.uuid4().hex
        try:
            self.assertEqual(store.read("test", key), (None, 0))
            self.assertEqual(store.write("test", key, {"name": "Тест"}, 0), 1)
            self.assertEqual(store.read("test", key), ({"name": "Тест"}, 1))
            with self.assertRaises(ConflictError):
                store.write("test", key, {}, 0)
            self.assertEqual(store.write("test", key, {"ok": True}, 1), 2)
            with self.assertRaises(ConflictError):
                store.write("test", key, {}, 1)
        finally:
            with store.transaction() as cursor:
                cursor.execute("DELETE FROM bridge_documents WHERE namespace=%s AND key=%s", ("test", key))

    def test_bridges_are_isolated_by_schema(self):
        import psycopg2
        suffix = uuid.uuid4().hex[:8]
        first, second = f"iso_a_{suffix}", f"iso_b_{suffix}"
        stores = [DocumentStore(DSN, schema=first), DocumentStore(DSN, schema=second)]
        try:
            for store in stores:
                store.initialize()
            stores[0].write("registry", "accounts", {"owner": "a"}, 0)
            self.assertEqual(stores[1].read("registry", "accounts"), (None, 0))
            stores[1].write("registry", "accounts", {"owner": "b"}, 0)
            self.assertEqual(stores[0].read("registry", "accounts"), ({"owner": "a"}, 1))
            self.assertEqual(stores[1].read("registry", "accounts"), ({"owner": "b"}, 1))
            db = PostgresConnection(DSN, schema=first)
            try:
                db.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT)").close()
                db.execute("INSERT INTO meta VALUES(?,?)", ("k", "v")).close()
                db.commit()
                columns = db.execute("PRAGMA table_info(meta)").fetchall()
                self.assertEqual([row["name"] for row in columns], ["key", "value"])
            finally:
                db.close()
            other = PostgresConnection(DSN, schema=second)
            try:
                self.assertEqual(other.execute("PRAGMA table_info(meta)").fetchall(), [])
            finally:
                other.close()
        finally:
            with closing(psycopg2.connect(DSN)) as connection:
                with connection, connection.cursor() as cursor:
                    for name in (first, second):
                        cursor.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')

    def test_relational_adapter(self):
        db = PostgresConnection(DSN)
        try:
            db.executescript("CREATE TEMP TABLE meta(key TEXT PRIMARY KEY,value TEXT); CREATE TEMP TABLE messages(id TEXT PRIMARY KEY, created REAL);")
            db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("a", "first"))
            db.execute("INSERT OR REPLACE INTO meta VALUES(?,?)", ("a", "second"))
            db.execute("INSERT OR IGNORE INTO messages VALUES(?,?)", ("m", 1234567890.125))
            db.execute("INSERT OR IGNORE INTO messages VALUES(?,?)", ("m", 0))
            db.commit()
            row = db.execute("SELECT value FROM meta WHERE key=?", ("a",)).fetchone()
            self.assertEqual(row[0], "second")
            self.assertEqual(row["value"], "second")
            self.assertEqual(db.execute("SELECT created FROM messages").fetchone()[0], 1234567890.125)
        finally:
            db.close()


if __name__ == "__main__":
    unittest.main()

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "authorization"))
from bridge_accounts import claim, require_access, release, OwnershipConflict


class AccountPermissions(unittest.TestCase):
    def setUp(self):
        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value.__enter__.return_value
        self.owner = "@alice:localhost"
        self.other = "@bob:localhost"

    def test_owner_access(self):
        self.cur.fetchone.return_value = (self.owner, "user")
        self.assertEqual(require_access(self.conn, self.owner, "whatsapp", "123"), self.owner)

    def test_other_user_denied(self):
        self.cur.fetchone.return_value = (self.owner, "user")
        with self.assertRaises(PermissionError):
            require_access(self.conn, self.other, "whatsapp", "123")

    def test_admin_cannot_read_other_account(self):
        self.cur.fetchone.return_value = (self.owner, "admin")
        with self.assertRaises(PermissionError):
            require_access(self.conn, self.other, "telegram", "123")

    def test_superuser_access(self):
        self.cur.fetchone.return_value = (self.owner, "superuser")
        self.assertEqual(require_access(self.conn, self.other, "telegram", "123"), self.owner)

    def test_duplicate_claim_denied(self):
        self.cur.fetchone.return_value = (self.owner,)
        with self.assertRaises(OwnershipConflict):
            claim(self.conn, "whatsapp", "123", self.other)

    def test_repeat_claim_allowed(self):
        self.cur.fetchone.return_value = (self.owner,)
        self.assertEqual(claim(self.conn, "whatsapp", "123", self.owner), self.owner)

    def test_unknown_account_denied(self):
        self.cur.fetchone.return_value = None
        with self.assertRaises(PermissionError):
            require_access(self.conn, self.other, "whatsapp", "123")

    def test_unauthorized_release_does_not_delete(self):
        self.cur.fetchone.return_value = (self.owner, "user")
        with self.assertRaises(PermissionError):
            release(self.conn, self.other, "whatsapp", "123")
        self.assertEqual(self.cur.execute.call_count, 1)


if __name__ == "__main__":
    unittest.main()

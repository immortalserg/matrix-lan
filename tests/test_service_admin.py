import hashlib
import hmac
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "authorization"))
with patch.dict(os.environ, {"MATRIX_LAN_DSN": "unused", "SYNAPSE_REGISTRATION_SECRET": "test-secret", "MATRIX_SERVER_NAME": "test.local"}):
    import api

class ServiceAdminTests(unittest.TestCase):
    def test_registration(self):
        with patch.dict(os.environ, {"SYNAPSE_ADMIN_ACCESS_TOKEN": ""}), patch.object(api, "ADMIN_TOKEN", None), patch.object(api, "request") as req:
            req.side_effect = [(200, {"nonce": "nonce"}), (200, {"user_id": "@matrix_lan_internal_admin:test.local", "access_token": "test-token"})]
            self.assertEqual(api.service_admin_token(), "test-token")
            body = req.call_args.args[1]
            self.assertTrue(body["admin"])
            expected = hmac.new(api.SECRET.encode(), "\0".join(("nonce", body["username"], body["password"], "admin")).encode(), hashlib.sha1).hexdigest()
            self.assertEqual(body["mac"], expected)
            self.assertEqual(api.service_admin_token(), "test-token")
            self.assertEqual(req.call_count, 2)

    def test_reserved_username(self):
        with self.assertRaises(api.RegistrationError):
            api.register_synapse("matrix_lan_internal_admin", "unused")

if __name__ == "__main__":
    unittest.main()

import hashlib
import hmac
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "authorization"))
with patch.dict(os.environ, {"MATRIX_LAN_DSN": "unused", "SYNAPSE_REGISTRATION_SECRET": "test-secret", "MATRIX_SERVER_NAME": "test.local"}):
    import api

class ServiceAdminTests(unittest.TestCase):
    def test_platform_hints(self):
        self.assertEqual(api.room_platforms(["@whatsappbot:test.local", "@telegram_123:test.local", "@gmailbot:test.local", "@signalbot:remote.local", None]), ["email", "telegram", "whatsapp"])
        self.assertEqual(api.room_platforms(["@ordinary:test.local", "@vkbot:remote.local"]), [])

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

class AdminHistoryTests(unittest.TestCase):
    def setUp(self):
        self.handler = api.Handler.__new__(api.Handler)
        self.handler.path = "/api/admin/users/test/rooms/test/messages"
        self.handler.send_json = MagicMock()
        self.handler.superuser = MagicMock(return_value="@admin:test.local")
        self.conn = MagicMock()
        self.cur = self.conn.cursor.return_value.__enter__.return_value
        self.cur.fetchone.return_value = (1,)

    def test_denied_role(self):
        self.handler.superuser.side_effect = PermissionError()
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token") as token:
            self.handler.admin_room_messages("@user:test.local", "!room:test.local")
            self.handler.send_json.assert_called_once_with(403, {"error": "forbidden"})
            token.assert_not_called()

    def test_unrelated_room(self):
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token", return_value="internal"), patch.object(api, "request", return_value=(200, {"joined_rooms": ["!other:test.local"]})) as req:
            self.handler.admin_room_messages("@user:test.local", "!room:test.local")
            self.handler.send_json.assert_called_once_with(403, {"error": "room_unavailable"})
            self.assertEqual(req.call_count, 1)

    def test_attachment_denied_role(self):
        self.handler.superuser.side_effect = PermissionError()
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token") as token:
            self.handler.admin_attachment("@user:test.local", "!room:test.local", "$event")
            self.handler.send_json.assert_called_once_with(403, {"error": "forbidden"})
            token.assert_not_called()

    def test_attachment_wrong_event_room(self):
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token", return_value="internal"), patch.object(api, "request", side_effect=[(200, {"joined_rooms": ["!room:test.local"]}), (200, {"access_token": "temporary"}), (200, {"room_id": "!other:test.local", "event_id": "$event", "type": "m.room.message"}), (200, {})]):
            self.handler.admin_attachment("@user:test.local", "!room:test.local", "$event")
            self.handler.send_json.assert_called_once_with(404, {"error": "attachment_unavailable"})

    def test_attachment_session_failure(self):
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token", return_value="internal"), patch.object(api, "request", side_effect=[(200, {"joined_rooms": ["!room:test.local"]}), (403, {})]) as req:
            self.handler.admin_attachment("@user:test.local", "!room:test.local", "$event")
            self.handler.send_json.assert_called_once_with(502, {"error": "admin_session_failed"})
            self.assertEqual(req.call_count, 2)

    def test_history_upstream_failure_revokes_session(self):
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token", return_value="internal"), patch.object(api, "request", side_effect=[(200, {"joined_rooms": ["!room:test.local"]}), (200, {"access_token": "temporary"}), OSError("offline"), (200, {})]) as req:
            self.handler.admin_room_messages("@user:test.local", "!room:test.local")
            self.handler.send_json.assert_called_once_with(503, {"error": "backend_unavailable"})
            req.assert_called_with("/_matrix/client/v3/logout", {}, token="temporary")

    def test_details_denied_role(self):
        self.handler.superuser.side_effect = PermissionError()
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token") as token:
            self.handler.admin_room_details("@user:test.local", "!room:test.local")
            self.handler.send_json.assert_called_once_with(403, {"error": "forbidden"})
            token.assert_not_called()

    def test_details_owner_candidates(self):
        self.cur.fetchall.return_value = [("whatsapp", "active", "CONNECTED"), ("whatsapp", "missing", "not_in_inventory"), ("telegram", "other", "CONNECTED")]
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token", return_value="internal"), patch.object(api, "request", side_effect=[(200, {"joined_rooms": ["!room:test.local"]}), (200, {"name": "Example", "joined_members": 2}), (200, {"members": ["@whatsappbot:test.local", "@user:test.local"]}), (200, {"state": []})]):
            self.handler.admin_room_details("@user:test.local", "!room:test.local")
            status, payload = self.handler.send_json.call_args.args
            self.assertEqual(status, 200)
            self.assertEqual(payload["candidate_accounts"], [{"bridge": "whatsapp", "login_id": "active", "status": "CONNECTED"}])
            self.assertEqual(payload["platform_hints"], ["whatsapp"])

    def test_members_availability_independent_of_state(self):
        for members, state, expected in [
            ((200, {"members": ["@user:test.local"]}), (503, {}), True),
            ((503, {}), (200, {"state": []}), False),
            ((200, {"members": "invalid"}), (200, {"state": []}), False),
        ]:
            with self.subTest(members=members, state=state):
                with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token", return_value="internal"), patch.object(api, "request", side_effect=[(200, {"joined_rooms": ["!room:test.local"]}), (200, {}), members, state]):
                    self.handler.admin_room_details("@user:test.local", "!room:test.local")
                    status, payload = self.handler.send_json.call_args.args
                    self.assertEqual(status, 200)
                    self.assertEqual(payload["members_available"], expected)

    def test_allowed_room(self):
        payload = {"chunk": [{"type": "m.room.message"}], "end": "next"}
        with patch.object(api.psycopg2, "connect", return_value=self.conn), patch.object(api, "service_admin_token", return_value="internal"), patch.object(api, "request", side_effect=[(200, {"joined_rooms": ["!room:test.local"]}), (200, {"access_token": "temporary"}), (200, payload), (200, {})]) as req:
            self.handler.admin_room_messages("@user:test.local", "!room:test.local")
            self.handler.send_json.assert_called_once_with(200, payload)
            self.assertEqual(req.call_count, 4)
            self.assertIn("/login", req.call_args_list[1].args[0])
            self.assertTrue(req.call_args_list[2].args[0].startswith("/_matrix/client/v3/rooms/"))
            self.assertEqual(req.call_args_list[2].kwargs["token"], "temporary")
            req.assert_called_with("/_matrix/client/v3/logout", {}, token="temporary")
            executed = " ".join(str(call.args[0]) for call in self.cur.execute.call_args_list)
            self.assertNotIn("matrix_lan_audit", executed)

if __name__ == "__main__":
    unittest.main()

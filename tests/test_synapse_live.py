"""Live Synapse contract test; run only against a disposable CI instance."""
import os
import sys
import unittest
import uuid
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "services" / "authorization"))


@unittest.skipUnless(os.getenv("MATRIX_LAN_LIVE_TEST") == "1", "requires disposable Synapse")
class SynapseLiveTests(unittest.TestCase):
    def test_history_contract(self):
        import api
        user = api.register_synapse("ci_" + uuid.uuid4().hex, uuid.uuid4().hex)
        mxid = user["user_id"]
        token = user["access_token"]
        status, room = api.request("/_matrix/client/v3/createRoom", {"preset": "private_chat"}, token=token)
        self.assertEqual(status, 200, room)
        room_id = quote(room["room_id"], safe="")
        admin = api.service_admin_token()
        base = "/_synapse/admin/v1/users/" + quote(mxid, safe="")
        status, joined = api.request(base + "/joined_rooms", token=admin)
        self.assertEqual(status, 200, joined)
        self.assertIn(room["room_id"], joined["joined_rooms"])
        import time
        status, login = api.request(base + "/login", {"valid_until_ms": int(time.time()*1000)+60000}, token=admin)
        self.assertEqual(status, 200, login.get("errcode"))
        temporary = login["access_token"]
        try:
            self.assertEqual(api.verify(temporary), mxid)
            status, history = api.request("/_matrix/client/v3/rooms/" + room_id + "/messages?dir=b&limit=10", token=temporary)
            self.assertEqual(status, 200, history)
            self.assertIsInstance(history["chunk"], list)
        finally:
            api.request("/_matrix/client/v3/logout", {}, token=temporary)
        self.assertEqual(api.verify(token), mxid)


if __name__ == "__main__":
    unittest.main()

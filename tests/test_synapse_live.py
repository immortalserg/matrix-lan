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
        import json
        from urllib.request import Request, urlopen
        marker = "matrix-lan-ci-" + uuid.uuid4().hex
        req = Request(api.SYNAPSE + "/_matrix/client/v3/rooms/" + room_id + "/send/m.room.message/" + uuid.uuid4().hex,
                      data=json.dumps({"msgtype": "m.text", "body": marker}).encode(),
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"}, method="PUT")
        with urlopen(req, timeout=12) as response:
            event_id = json.load(response)["event_id"]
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
            self.assertTrue(any(e.get("event_id") == event_id and e.get("content", {}).get("body") == marker for e in history["chunk"]))
            status, event = api.request("/_matrix/client/v3/rooms/" + room_id + "/event/" + quote(event_id, safe=""), token=temporary)
            self.assertEqual(status, 200, event)
            self.assertEqual(event["content"]["body"], marker)
            status, members = api.request("/_synapse/admin/v1/rooms/" + room_id + "/members", token=admin)
            self.assertEqual(status, 200, members)
            self.assertIn(mxid, members["members"])
        finally:
            api.request("/_matrix/client/v3/logout", {}, token=temporary)
        self.assertEqual(api.verify(token), mxid)
        status, _ = api.request("/_matrix/client/v3/account/whoami", token=temporary)
        self.assertEqual(status, 401)

    def test_attachment_contract(self):
        import api
        import json
        import time
        from urllib.request import Request, urlopen
        owner = api.register_synapse("ci_" + uuid.uuid4().hex, uuid.uuid4().hex)
        outsider = api.register_synapse("ci_" + uuid.uuid4().hex, uuid.uuid4().hex)
        token = owner["access_token"]
        status, room = api.request("/_matrix/client/v3/createRoom", {"preset": "private_chat"}, token=token)
        self.assertEqual(status, 200, room)
        base = "/_matrix/client/v3/rooms/" + quote(room["room_id"], safe="")
        payload = b"matrix-lan attachment test"
        req = Request(api.SYNAPSE + "/_matrix/media/v3/upload?filename=ci.txt",
                      data=payload, headers={"Authorization": "Bearer " + token,
                                             "Content-Type": "text/plain"}, method="POST")
        with urlopen(req, timeout=12) as response:
            uri = json.load(response)["content_uri"]
        req = Request(api.SYNAPSE + base + "/send/m.room.message/" + uuid.uuid4().hex,
                      data=json.dumps({"msgtype": "m.file", "body": "ci.txt", "url": uri,
                                       "info": {"size": len(payload), "mimetype": "text/plain"}}).encode(),
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"}, method="PUT")
        with urlopen(req, timeout=12) as response:
            event_id = json.load(response)["event_id"]
        event_path = base + "/event/" + quote(event_id, safe="")
        status, _ = api.request(event_path, token=outsider["access_token"])
        self.assertIn(status, (403, 404))
        admin_path = "/_synapse/admin/v1/users/" + quote(owner["user_id"], safe="") + "/login"
        status, login = api.request(admin_path, {"valid_until_ms": int(time.time()*1000)+60000},
                                    token=api.service_admin_token())
        self.assertEqual(status, 200, login.get("errcode"))
        temporary = login["access_token"]
        try:
            status, event = api.request(event_path, token=temporary)
            self.assertEqual(status, 200, event)
            self.assertEqual(event["content"]["url"], uri)
            server, media_id = uri.removeprefix("mxc://").split("/", 1)
            req = Request(api.SYNAPSE + "/_matrix/client/v1/media/download/" +
                          quote(server, safe="") + "/" + quote(media_id, safe=""),
                          headers={"Authorization": "Bearer " + temporary})
            with urlopen(req, timeout=12) as response:
                self.assertEqual(response.read(), payload)
        finally:
            api.request("/_matrix/client/v3/logout", {}, token=temporary)
        status, _ = api.request("/_matrix/client/v3/account/whoami", token=temporary)
        self.assertEqual(status, 401)


if __name__ == "__main__":
    unittest.main()

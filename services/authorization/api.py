"""Matrix-LAN onboarding HTTP service.

Requires psycopg2 and MATRIX_LAN_DSN, SYNAPSE_REGISTRATION_SECRET,
MATRIX_SERVER_NAME. Synapse public registration remains disabled.
"""
import hashlib
import hmac
import json
import os
import stat
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from urllib.parse import urlsplit, urlencode
from bridge_accounts import claim, require_access, release, OwnershipConflict

import psycopg2
from registration import (
    RegistrationError, bootstrap_first_user, create_invite,
    is_bootstrapped, redeem_invite, revoke_invite, change_role,
)

DSN = os.environ["MATRIX_LAN_DSN"]
SECRET = os.environ["SYNAPSE_REGISTRATION_SECRET"]
SERVER = os.environ["MATRIX_SERVER_NAME"]
SYNAPSE = os.environ.get("SYNAPSE_URL", "http://synapse:8008").rstrip("/")
USER_RE = re.compile(r"^[a-z0-9._=/-]{1,80}$")
RATE = {}
RATE_LOCK = threading.Lock()


def request(path, body=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None if body is None else json.dumps(body).encode()
    req = Request(SYNAPSE + path, data=data, headers=headers)
    try:
        with urlopen(req, timeout=12) as response:
            return response.status, json.load(response)
    except HTTPError as exc:
        try:
            result = json.load(exc)
        except (ValueError, UnicodeDecodeError):
            result = {}
        return exc.code, result


def room_platforms(members):
    """Display hints only; never use naming conventions for authorization."""
    platforms = ("whatsapp", "telegram", "facebook", "instagram", "signal",
                 "twitter", "tiktok", "linkedin", "email", "threads", "ok",
                 "vk", "wechat", "imo", "taobao", "pinduoduo")
    found = set()
    for member in members:
        if not isinstance(member, str) or not member.startswith("@"):
            continue
        local, sep, domain = member[1:].partition(":")
        if not sep or domain != SERVER:
            continue
        for platform in platforms:
            prefix = "gmail" if platform == "email" else platform
            if local == prefix + "bot" or local.startswith(prefix + "_"):
                found.add(platform)
    return sorted(found)


def verify(token):
    status, data = request("/_matrix/client/v3/account/whoami", token=token)
    if status != 200:
        raise PermissionError("Invalid Matrix session")
    return data["user_id"]


def register_synapse(username, password):
    if username.lower() == "matrix_lan_internal_admin":
        raise RegistrationError("Reserved username")
    # Synapse shared-secret registration; never expose SECRET to clients.
    status, nonce_data = request("/_synapse/admin/v1/register")
    if status != 200:
        raise RegistrationError("Synapse registration unavailable")
    nonce = nonce_data["nonce"]
    mac = hmac.new(SECRET.encode(), "\0".join(
        (nonce, username, password, "notadmin")
    ).encode(), hashlib.sha1).hexdigest()
    status, data = request("/_synapse/admin/v1/register", {
        "nonce": nonce, "username": username, "password": password,
        "admin": False, "mac": mac,
    })
    if status == 400 and data.get("errcode") == "M_USER_IN_USE":
        login_status, login = request("/_matrix/client/v3/login", {
            "type": "m.login.password",
            "identifier": {"type": "m.id.user", "user": username},
            "password": password,
            "initial_device_display_name": "Matrix-LAN registration recovery",
        })
        if login_status != 200:
            raise RegistrationError("Matrix username already exists")
        if login.get("user_id") != f"@{username}:{SERVER}":
            raise RegistrationError("Unexpected Matrix login identity")
        return login
    if status != 200:
        raise RegistrationError("Matrix account registration failed")
    return data


ADMIN_LOCK = threading.Lock()
ADMIN_TOKEN = None


def service_admin_token():
    """Create a dedicated internal admin on demand; cache only in memory."""
    global ADMIN_TOKEN
    explicit = os.getenv("SYNAPSE_ADMIN_ACCESS_TOKEN")
    if explicit:
        return explicit
    with ADMIN_LOCK:
        if ADMIN_TOKEN:
            return ADMIN_TOKEN
        username = "matrix_lan_internal_admin"
        password = hmac.new(SECRET.encode(), b"matrix-lan-service-admin-v1", hashlib.sha256).hexdigest()
        status, nonce_data = request("/_synapse/admin/v1/register")
        if status != 200:
            raise OSError("Service registration unavailable")
        nonce = nonce_data["nonce"]
        mac = hmac.new(SECRET.encode(), "\0".join(
            (nonce, username, password, "admin")
        ).encode(), hashlib.sha1).hexdigest()
        status, data = request("/_synapse/admin/v1/register", {
            "nonce": nonce, "username": username, "password": password,
            "admin": True, "mac": mac,
        })
        if status == 400 and data.get("errcode") == "M_USER_IN_USE":
            status, data = request("/_matrix/client/v3/login", {
                "type": "m.login.password",
                "identifier": {"type": "m.id.user", "user": username},
                "password": password,
            })
        if status != 200 or data.get("user_id") != f"@{username}:{SERVER}" or not data.get("access_token"):
            raise OSError("Service authentication failed")
        ADMIN_TOKEN = data["access_token"]
        return ADMIN_TOKEN


def allowed(ip):
    now = time.monotonic()
    with RATE_LOCK:
        entries = [t for t in RATE.get(ip, []) if now - t < 60]
        if len(entries) >= 5:
            RATE[ip] = entries
            return False
        entries.append(now)
        RATE[ip] = entries
        return True


# Only adapters with a verified per-user provisioning contract belong here.
PROVISIONING_PORTS = {"whatsapp": 29318, "telegram": 29317}


def provisioning_url(bridge):
    if bridge not in PROVISIONING_PORTS:
        raise ValueError("Unsupported provisioning adapter")
    return os.getenv(bridge.upper() + "_PROVISIONING_URL",
                     "http://matrix-bridges:" + str(PROVISIONING_PORTS[bridge])).rstrip("/")


class Handler(BaseHTTPRequestHandler):
    def send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        length = int(self.headers.get("Content-Length", "-1"))
        if not 0 <= length <= 4096:
            raise RegistrationError("Invalid request size")
        result = json.loads(self.rfile.read(length))
        if not isinstance(result, dict):
            raise RegistrationError("Expected JSON object")
        return result

    def superuser(self, conn):
        authorization = self.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            raise PermissionError("Bearer token required")
        mxid = verify(authorization[7:])
        with conn.cursor() as cur:
            cur.execute("SELECT role FROM matrix_lan_users WHERE mxid=%s", (mxid,))
            row = cur.fetchone()
        if not row or row[0] != "superuser":
            raise PermissionError("Superuser required")
        return mxid

    def list_bridge_accounts(self):
        try:
            from contextlib import closing
            authorization = self.headers.get("Authorization", "")
            if not authorization.startswith("Bearer "):
                raise PermissionError("Bearer token required")
            actor = verify(authorization[7:])
            with closing(psycopg2.connect(DSN)) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT role FROM matrix_lan_users WHERE mxid=%s", (actor,))
                    role = cur.fetchone()
                    if not role:
                        raise PermissionError("Unknown Matrix-LAN user")
                    query = """SELECT a.bridge,a.login_id,a.owner_mxid,a.created_at,
                        r.state,r.health,r.checked_at,a.account_status,a.status_checked_at FROM matrix_lan_bridge_accounts a
                        LEFT JOIN matrix_lan_bridge_runtime r ON r.bridge=a.bridge"""
                    if role[0] == "superuser":
                        cur.execute(query + " ORDER BY a.owner_mxid,a.bridge,a.login_id")
                    else:
                        cur.execute(query + " WHERE a.owner_mxid=%s ORDER BY a.bridge,a.login_id", (actor,))
                    accounts = [{"bridge": bridge, "login_id": login_id,
                                 "owner_mxid": owner, "created_at": created.isoformat(),
                                 "bridge_runtime": {"state": state, "health": health,
                                                    "checked_at": checked.isoformat() if checked else None},
                                 "account_status": account_status,
                                 "status_checked_at": status_checked.isoformat() if status_checked else None}
                                for bridge, login_id, owner, created, state, health, checked, account_status, status_checked in cur.fetchall()]
            return self.send_json(200, {"accounts": accounts})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def admin_user_rooms(self, target):
        """Use a dedicated server credential, never a user's password or token."""
        from contextlib import closing
        from urllib.parse import quote
        try:
            with closing(psycopg2.connect(DSN)) as conn:
                with conn:
                    actor = self.superuser(conn)
                    if len(target) > 255 or not target.startswith("@"):
                        return self.send_json(400, {"error": "invalid_target"})
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1 FROM matrix_lan_users WHERE mxid=%s", (target,))
                        if not cur.fetchone():
                            return self.send_json(404, {"error": "unknown_user"})
                        credential = service_admin_token()
                        if not credential:
                            return self.send_json(503, {"error": "admin_backend_not_configured"})
                        cur.execute("INSERT INTO matrix_lan_audit (actor_mxid,target_mxid,action) VALUES (%s,%s,%s)",
                                    (actor, target, "admin_read_rooms"))
                status, result = request("/_synapse/admin/v1/users/" +
                                         quote(target, safe="") + "/joined_rooms",
                                         token=credential)
                if status != 200 or not isinstance(result.get("joined_rooms"), list):
                    return self.send_json(502, {"error": "admin_room_list_failed"})
                return self.send_json(200, {"user_id": target, "joined_rooms": result["joined_rooms"]})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError, ValueError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def admin_room_details(self, target, room):
        from contextlib import closing
        from urllib.parse import quote
        try:
            if not target.startswith("@") or not room.startswith("!") or max(len(target), len(room)) > 255:
                return self.send_json(400, {"error": "invalid_query"})
            with closing(psycopg2.connect(DSN)) as conn:
                with conn:
                    actor = self.superuser(conn)
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1 FROM matrix_lan_users WHERE mxid=%s", (target,))
                        if not cur.fetchone():
                            return self.send_json(404, {"error": "unknown_user"})
                        cur.execute("SELECT bridge,login_id,account_status FROM matrix_lan_bridge_accounts WHERE owner_mxid=%s ORDER BY bridge,login_id", (target,))
                        accounts = cur.fetchall()
                        cur.execute("INSERT INTO matrix_lan_audit (actor_mxid,target_mxid,action) VALUES (%s,%s,%s)", (actor, target, "admin_read_room_details"))
            credential = service_admin_token()
            status, inventory = request("/_synapse/admin/v1/users/" + quote(target, safe="") + "/joined_rooms", token=credential)
            if status != 200 or not isinstance(inventory.get("joined_rooms"), list):
                return self.send_json(502, {"error": "admin_room_list_failed"})
            if room not in inventory["joined_rooms"]:
                return self.send_json(403, {"error": "room_unavailable"})
            base = "/_synapse/admin/v1/rooms/" + quote(room, safe="")
            status, details = request(base, token=credential)
            if status != 200 or not isinstance(details, dict):
                return self.send_json(502, {"error": "room_details_failed"})
            status, members = request(base + "/members", token=credential)
            members_available = status == 200 and isinstance(members, dict) and isinstance(members.get("members"), list)
            users = members["members"] if members_available else []
            if not isinstance(users, list):
                users = []
            hints = room_platforms(users)
            # A bridge login's advertised space is an exact match only for
            # that space itself, not proof of ownership of its child portals.
            status, state_events = request(base + "/state", token=credential)
            events = state_events.get("state", []) if status == 200 and isinstance(state_events, dict) else []
            bridge_info = []
            for event in events if isinstance(events, list) else []:
                if not isinstance(event, dict) or event.get("type") not in ("m.bridge", "uk.half-shot.bridge"):
                    continue
                content = event.get("content")
                if not isinstance(content, dict):
                    continue
                protocol = content.get("protocol")
                channel = content.get("channel")
                if not isinstance(protocol, dict) or not isinstance(channel, dict):
                    continue
                sender = event.get("sender")
                platforms = room_platforms([sender])
                if not platforms or sender not in users:
                    continue
                bridge_info.append({"platform_hints": platforms,
                                    "protocol_id": str(protocol.get("id", ""))[:128],
                                    "channel_id": str(channel.get("id", ""))[:255],
                                    "channel_name": str(channel.get("displayname", ""))[:255]})
            return self.send_json(200, {
                "bridge_info": bridge_info[:16],
                "candidate_accounts": [{"bridge": bridge, "login_id": login, "status": state}
                                       for bridge, login, state in accounts
                                       if bridge in hints and state != "not_in_inventory"],
                "room_id": room,
                "name": details.get("name"),
                "canonical_alias": details.get("canonical_alias"),
                "joined_members": details.get("joined_members"),
                "encrypted": details.get("encryption") is not None,
                "members": [v for v in users[:100] if isinstance(v, str)],
                "members_truncated": len(users) > 100,
                "platform_hints": room_platforms(users),
                "members_available": members_available,
            })
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError, ValueError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def admin_attachment(self, target, room, event_id):
        from contextlib import closing
        from urllib.parse import quote
        from urllib.request import build_opener, HTTPRedirectHandler
        class NoRedirect(HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None
        try:
            if not target.startswith("@") or not room.startswith("!") or not event_id.startswith("$") or max(map(len, (target, room, event_id))) > 255:
                return self.send_json(400, {"error": "invalid_query"})
            with closing(psycopg2.connect(DSN)) as conn:
                with conn:
                    actor = self.superuser(conn)
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1 FROM matrix_lan_users WHERE mxid=%s", (target,))
                        if not cur.fetchone():
                            return self.send_json(404, {"error": "unknown_user"})
                        cur.execute("INSERT INTO matrix_lan_audit (actor_mxid,target_mxid,action) VALUES (%s,%s,%s)", (actor, target, "admin_download_attachment"))
            credential = service_admin_token()
            status, inventory = request("/_synapse/admin/v1/users/" + quote(target, safe="") + "/joined_rooms", token=credential)
            if status != 200 or not isinstance(inventory.get("joined_rooms"), list):
                return self.send_json(502, {"error": "admin_room_list_failed"})
            if room not in inventory["joined_rooms"]:
                return self.send_json(403, {"error": "room_unavailable"})
            status, login = request("/_synapse/admin/v1/users/" + quote(target, safe="") + "/login",
                                    {"valid_until_ms": int(time.time() * 1000) + 60000}, token=credential)
            temporary = login.get("access_token") if isinstance(login, dict) else None
            if status != 200 or not isinstance(temporary, str) or not temporary:
                return self.send_json(502, {"error": "admin_session_failed"})
            try:
                status, event = request("/_matrix/client/v3/rooms/" + quote(room, safe="") + "/event/" + quote(event_id, safe=""), token=temporary)
                if status != 200 or event.get("room_id", room) != room or event.get("event_id") != event_id or event.get("type") != "m.room.message":
                    return self.send_json(404, {"error": "attachment_unavailable"})
                content = event.get("content", {})
                uri = content.get("url", "")
                if content.get("msgtype") not in ("m.file", "m.image", "m.audio", "m.video") or not isinstance(uri, str):
                    return self.send_json(404, {"error": "attachment_unavailable"})
                match = re.fullmatch(r"mxc://([A-Za-z0-9.:[\]-]+)/([A-Za-z0-9_-]{1,255})", uri)
                if not match:
                    return self.send_json(404, {"error": "attachment_unavailable"})
                url = SYNAPSE + "/_matrix/client/v1/media/download/" + "/".join(quote(v, safe="") for v in match.groups())
                req = Request(url, headers={"Authorization": "Bearer " + temporary})
                with build_opener(NoRedirect()).open(req, timeout=30) as response:
                    data = response.read(20 * 1024 * 1024 + 1)
            finally:
                try:
                    request("/_matrix/client/v3/logout", {}, token=temporary)
                except (OSError, ValueError):
                    pass
            if len(data) > 20 * 1024 * 1024:
                return self.send_json(413, {"error": "attachment_too_large"})
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", "attachment")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError, ValueError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def admin_room_messages(self, target, room):
        from contextlib import closing
        from urllib.parse import quote, parse_qs
        try:
            query = parse_qs(urlsplit(self.path).query)
            limit = int(query.get("limit", ["50"])[0])
            cursor = query.get("from", [""])[0]
            if not 1 <= limit <= 100 or len(cursor) > 4096 or not target.startswith("@") or not room.startswith("!") or max(len(target), len(room)) > 255:
                return self.send_json(400, {"error": "invalid_query"})
            with closing(psycopg2.connect(DSN)) as conn:
                with conn:
                    actor = self.superuser(conn)
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1 FROM matrix_lan_users WHERE mxid=%s", (target,))
                        if not cur.fetchone():
                            return self.send_json(404, {"error": "unknown_user"})
                        cur.execute("INSERT INTO matrix_lan_audit (actor_mxid,target_mxid,action) VALUES (%s,%s,%s)",
                                    (actor, target, "admin_read_messages"))
                credential = service_admin_token()
                status, inventory = request("/_synapse/admin/v1/users/" + quote(target, safe="") + "/joined_rooms", token=credential)
                if status != 200 or not isinstance(inventory.get("joined_rooms"), list):
                    return self.send_json(502, {"error": "admin_room_list_failed"})
                if room not in inventory["joined_rooms"]:
                    return self.send_json(403, {"error": "room_unavailable"})
                params = {"dir": "b", "limit": limit}
                if cursor:
                    params["from"] = cursor
                # Use the standard client history API with a short-lived
                # Synapse admin-issued token for the selected local user.
                status, login = request("/_synapse/admin/v1/users/" + quote(target, safe="") + "/login",
                                        {"valid_until_ms": int(time.time() * 1000) + 60000}, token=credential)
                temporary = login.get("access_token") if isinstance(login, dict) else None
                if status != 200 or not isinstance(temporary, str) or not temporary:
                    return self.send_json(502, {"error": "admin_session_failed"})
                try:
                    status, result = request("/_matrix/client/v3/rooms/" + quote(room, safe="") +
                                             "/messages?" + urlencode(params), token=temporary)
                finally:
                    try:
                        request("/_matrix/client/v3/logout", {}, token=temporary)
                    except (OSError, ValueError):
                        pass
                if status != 200 or not isinstance(result.get("chunk"), list):
                    return self.send_json(502, {"error": "admin_messages_failed"})
                return self.send_json(200, result)
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except ValueError:
            return self.send_json(400, {"error": "invalid_query"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def list_audit(self):
        """Read administrative activity without exposing credentials or messages."""
        from contextlib import closing
        from urllib.parse import parse_qs
        try:
            query = parse_qs(urlsplit(self.path).query)
            limit = int(query.get("limit", ["100"])[0])
            if not 1 <= limit <= 500:
                raise ValueError("Invalid limit")
            target = query.get("target", [None])[0]
            if target is not None and (len(target) > 255 or not target.startswith("@")):
                raise ValueError("Invalid target")
            with closing(psycopg2.connect(DSN)) as conn:
                self.superuser(conn)
                with conn.cursor() as cur:
                    sql = """SELECT actor_mxid,target_mxid,action,old_role,new_role,created_at
                             FROM matrix_lan_audit"""
                    if target is not None:
                        cur.execute(sql + " WHERE target_mxid=%s ORDER BY created_at DESC LIMIT %s",
                                    (target, limit))
                    else:
                        cur.execute(sql + " ORDER BY created_at DESC LIMIT %s", (limit,))
                    rows = [{"actor_mxid": actor, "target_mxid": subject,
                             "action": action, "old_role": old, "new_role": new,
                             "created_at": created.isoformat()}
                            for actor, subject, action, old, new, created in cur.fetchall()]
            return self.send_json(200, {"audit": rows})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except ValueError:
            return self.send_json(400, {"error": "invalid_query"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def do_GET(self):
        from urllib.parse import unquote
        details = re.fullmatch(r"/api/admin/users/([^/]+)/rooms/([^/]+)/details", urlsplit(self.path).path)
        if details:
            return self.admin_room_details(*(unquote(value) for value in details.groups()))
        attachment = re.fullmatch(r"/api/admin/users/([^/]+)/rooms/([^/]+)/attachments/([^/]+)", urlsplit(self.path).path)
        if attachment:
            return self.admin_attachment(*(unquote(value) for value in attachment.groups()))
        messages = re.fullmatch(r"/api/admin/users/([^/]+)/rooms/([^/]+)/messages", urlsplit(self.path).path)
        if messages:
            return self.admin_room_messages(*(unquote(value) for value in messages.groups()))
        rooms = re.fullmatch(r"/api/admin/users/([^/]+)/rooms", urlsplit(self.path).path)
        if rooms:
            return self.admin_user_rooms(unquote(rooms.group(1)))
        if urlsplit(self.path).path == "/api/admin/audit":
            return self.list_audit()
        if urlsplit(self.path).path == "/api/admin/bridge-accounts":
            return self.list_bridge_accounts()
        path = urlsplit(self.path).path
        logs = re.fullmatch(r"/api/admin/bridges/([a-z0-9]+)/logs", path)
        if logs:
            return self.bridge_logs(logs.group(1))
        if path not in ("/api/setup/status", "/api/admin/users", "/api/admin/invites", "/api/admin/bridges"):
            return self.send_json(404, {"error": "not_found"})
        try:
            with psycopg2.connect(DSN) as conn:
                if path == "/api/setup/status":
                    return self.send_json(200, {"initialized": is_bootstrapped(conn)})
                self.superuser(conn)
                if path == "/api/admin/bridges":
                    with open("/app/bridge-catalog.json", encoding="utf-8") as catalog:
                        inventory = json.load(catalog)
                    with conn.cursor() as cur:
                        cur.execute("SELECT bridge, desired_enabled FROM matrix_lan_bridge_settings")
                        preferences = dict(cur.fetchall())
                        cur.execute("SELECT api_id, applied_at FROM matrix_lan_telegram_credentials WHERE singleton")
                        telegram = cur.fetchone()
                        cur.execute("SELECT bridge,state,health,checked_at FROM matrix_lan_bridge_runtime")
                        observed = {key: {'state': state, 'health': health, 'checked_at': checked.isoformat()} for key,state,health,checked in cur.fetchall()}
                        cur.execute("SELECT bridge,generation,applied_generation,requested_at FROM matrix_lan_bridge_restart")
                        restarts = {key: {"generation": str(gen), "applied_generation": str(applied),
                                          "pending": gen > applied, "requested_at": requested.isoformat()}
                                    for key,gen,applied,requested in cur.fetchall()}
                    for bridge in inventory["bridges"]:
                        bridge["desired_enabled"] = preferences.get(bridge["id"], bridge["prepared"])
                        bridge["runtime"] = observed.get(bridge["id"])
                        bridge["restart"] = restarts.get(bridge["id"])
                        if bridge["id"] == "telegram":
                            bridge["credentials"] = {"configured": bool(telegram), "api_id": telegram[0] if telegram else None, "applied": bool(telegram and telegram[1]), "applied_at": telegram[1].isoformat() if telegram and telegram[1] else None}
                    return self.send_json(200, inventory)
                with conn.cursor() as cur:
                    if path == "/api/admin/users":
                        cur.execute("SELECT mxid,role,created_at FROM matrix_lan_users ORDER BY created_at")
                        users = [{"mxid": mxid, "role": role, "created_at": created.isoformat()}
                                 for mxid, role, created in cur.fetchall()]
                        return self.send_json(200, {"users": users})
                    cur.execute("SELECT id,expires_at,consumed_at,revoked_at "
                                "FROM matrix_lan_registration_invites ORDER BY id DESC LIMIT 200")
                    invites = [{"id": invite_id, "expires_at": expires.isoformat(),
                                "consumed": consumed is not None, "revoked": revoked is not None}
                               for invite_id, expires, consumed, revoked in cur.fetchall()]
                    return self.send_json(200, {"invites": invites})
        except PermissionError:
            self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError):
            self.send_json(503, {"error": "backend_unavailable"})

    def bridge_logs(self, bridge_id):
        try:
            with psycopg2.connect(DSN) as conn:
                actor = self.superuser(conn)
                with open("/app/bridge-catalog.json", encoding="utf-8") as source:
                    if not any(b["id"] == bridge_id for b in json.load(source)["bridges"]):
                        return self.send_json(404, {"error": "bridge_unknown"})
                # Audit access without copying log content into the audit table.
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO matrix_lan_audit (actor_mxid,target_mxid,action) VALUES (%s,%s,%s)",
                                (actor, bridge_id, "bridge_logs_read"))
            root = "/var/log/matrix-bridges"
            fd = os.open(root + "/" + bridge_id + ".log",
                         os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return self.send_json(404, {"error": "log_unavailable"})
                stream.seek(max(0, info.st_size - 32768))
                content = stream.read(32768).decode("utf-8", errors="replace")
            return self.send_json(200, {"bridge": bridge_id, "log": content,
                                        "truncated": info.st_size > 32768})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except FileNotFoundError:
            return self.send_json(404, {"error": "log_unavailable"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def do_DELETE(self):
        match = re.fullmatch(r"/api/admin/invites/([1-9][0-9]*)", urlsplit(self.path).path)
        if not match:
            return self.send_json(404, {"error": "not_found"})
        try:
            auth = self.headers.get("Authorization", "")
            if not auth.startswith("Bearer "):
                raise PermissionError("Missing bearer token")
            with psycopg2.connect(DSN) as conn:
                actor = self.superuser(conn)
                changed = revoke_invite(conn, actor, int(match.group(1)))
            return self.send_json(200 if changed else 404, {"revoked": changed})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def bridge_preference(self, bridge_id):
        try:
            with psycopg2.connect(DSN) as conn:
                actor = self.superuser(conn)
                data = self.body()
                enabled = data.get("enabled")
                if type(enabled) is not bool:
                    raise RegistrationError("enabled must be boolean")
                with open("/app/bridge-catalog.json", encoding="utf-8") as source:
                    bridges = json.load(source)["bridges"]
                bridge = next((b for b in bridges if b["id"] == bridge_id), None)
                if not bridge or not bridge["available"]:
                    return self.send_json(404, {"error": "bridge_unavailable"})
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO matrix_lan_bridge_settings (bridge, desired_enabled, updated_by) VALUES (%s,%s,%s) ON CONFLICT (bridge) DO UPDATE SET desired_enabled=EXCLUDED.desired_enabled, updated_by=EXCLUDED.updated_by, updated_at=now()", (bridge_id, enabled, actor))
                conn.commit()
                return self.send_json(200, {"desired_enabled": enabled, "applied": False})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (RegistrationError, ValueError):
            return self.send_json(400, {"error": "invalid_request"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def telegram_credentials(self):
        try:
            with psycopg2.connect(DSN) as conn:
                actor = self.superuser(conn)
                data = self.body()
                api_id, api_hash = data.get("api_id"), data.get("api_hash")
                if type(api_id) is not int or not 0 < api_id <= 2147483647 or not isinstance(api_hash, str) or not re.fullmatch(r"[a-fA-F0-9]{32}", api_hash):
                    return self.send_json(400, {"error": "invalid_telegram_credentials"})
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO matrix_lan_telegram_credentials (singleton,api_id,api_hash,updated_by) VALUES (true,%s,%s,%s) ON CONFLICT (singleton) DO UPDATE SET api_id=EXCLUDED.api_id,api_hash=EXCLUDED.api_hash,updated_by=EXCLUDED.updated_by,updated_at=now(),applied_at=NULL", (api_id,api_hash,actor))
                conn.commit()
                return self.send_json(200, {"configured": True, "api_id": api_id, "applied": False})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (RegistrationError, ValueError):
            return self.send_json(400, {"error": "invalid_request"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def do_PATCH(self):
        if urlsplit(self.path).path == "/api/admin/bridges/telegram/credentials":
            return self.telegram_credentials()
        bridge = re.fullmatch(r"/api/admin/bridges/([a-z0-9_-]+)", urlsplit(self.path).path)
        if bridge:
            return self.bridge_preference(bridge.group(1))
        match = re.fullmatch(r"/api/admin/users/(@[^/]+)/role", urlsplit(self.path).path)
        if not match:
            return self.send_json(404, {"error": "not_found"})
        if not allowed(self.client_address[0]):
            return self.send_json(429, {"error": "rate_limited"})
        try:
            data = self.body()
            role = data.get("role")
            with psycopg2.connect(DSN) as conn:
                actor = self.superuser(conn)
                changed = change_role(conn, actor, match.group(1), role)
                conn.commit()
            return self.send_json(200, {"changed": changed, "role": role})
        except RegistrationError as exc:
            return self.send_json(400, {"error": str(exc)})
        except (ValueError, json.JSONDecodeError):
            return self.send_json(400, {"error": "invalid_request"})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def restart_bridge(self, bridge_id):
        try:
            with psycopg2.connect(DSN) as conn:
                actor = self.superuser(conn)
                with open("/app/bridge-catalog.json", encoding="utf-8") as source:
                    bridge = next((b for b in json.load(source)["bridges"] if b["id"] == bridge_id), None)
                if not bridge or not bridge["available"] or not bridge["prepared"]:
                    return self.send_json(404, {"error": "bridge_unavailable"})
                with conn.cursor() as cur:
                    cur.execute("SELECT desired_enabled FROM matrix_lan_bridge_settings WHERE bridge=%s", (bridge_id,))
                    row = cur.fetchone()
                    if row and not row[0]:
                        return self.send_json(409, {"error": "bridge_disabled"})
                    cur.execute("""INSERT INTO matrix_lan_bridge_restart (bridge,requested_by)
                        VALUES (%s,%s) ON CONFLICT (bridge) DO UPDATE SET
                        generation=matrix_lan_bridge_restart.generation+1,
                        requested_by=EXCLUDED.requested_by,requested_at=now()
                        RETURNING generation""", (bridge_id, actor))
                    generation = cur.fetchone()[0]
                    cur.execute("INSERT INTO matrix_lan_audit (actor_mxid,target_mxid,action) VALUES (%s,%s,%s)",
                                (actor, bridge_id, "bridge_restart_requested"))
                conn.commit()
            return self.send_json(202, {"generation": str(generation), "status": "queued"})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def sync_bridge_accounts(self, bridge):
        """Discover logins from the bridge itself, never from request JSON."""
        from contextlib import closing
        authorization = self.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            return self.send_json(403, {"error": "forbidden"})
        try:
            actor = verify(authorization[7:])
            with closing(psycopg2.connect(DSN)) as conn:
                with conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1 FROM matrix_lan_users WHERE mxid=%s", (actor,))
                        if not cur.fetchone():
                            raise PermissionError("Unknown user")
                    base = provisioning_url(bridge)
                    req = Request(base + "/_matrix/provision/v3/whoami?" + urlencode({"user_id": actor}),
                                  headers={"Authorization": authorization})
                    with urlopen(req, timeout=12) as response:
                        data = json.load(response)
                    logins = data.get("logins") if isinstance(data, dict) else None
                    if not isinstance(logins, list) or any(
                        not isinstance(row, dict) or not isinstance(row.get("id"), str)
                        or not 0 < len(row["id"]) <= 1024 for row in logins
                    ):
                        return self.send_json(502, {"error": "invalid_bridge_response"})
                    ids = {}
                    for row in logins:
                        login_id = row.get("id")
                        if isinstance(login_id, str) and 0 < len(login_id) <= 1024:
                            state = row.get('state')
                            event = state.get('state_event') if isinstance(state, dict) else None
                            ids[login_id] = event if isinstance(event, str) and 0 < len(event) <= 64 else 'unknown'
                    for login_id in sorted(ids):
                        claim(conn, bridge, login_id, actor)
                        with conn.cursor() as cur:
                            cur.execute("UPDATE matrix_lan_bridge_accounts SET account_status=%s,status_checked_at=now() WHERE bridge=%s AND login_id=%s AND owner_mxid=%s", (ids[login_id], bridge, login_id, actor))
                    # Missing logins are retained for ownership safety, but
                    # must not continue to appear connected after a fresh inventory.
                    with conn.cursor() as cur:
                        cur.execute("""UPDATE matrix_lan_bridge_accounts
                            SET account_status='not_in_inventory', status_checked_at=now()
                            WHERE bridge=%s AND owner_mxid=%s
                            AND NOT (login_id = ANY(%s::text[]))""",
                            (bridge, actor, list(ids)))
            return self.send_json(200, {"registered": len(ids)})
        except OwnershipConflict:
            return self.send_json(409, {"error": "account_ownership_conflict"})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError, ValueError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def confirm_bridge_disconnect(self, bridge):
        """Release a stale ownership record only after a fresh native inventory."""
        from contextlib import closing
        authorization = self.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            return self.send_json(403, {"error": "forbidden"})
        try:
            actor = verify(authorization[7:])
            login_id = self.body().get("login_id")
            if not isinstance(login_id, str) or not 0 < len(login_id) <= 1024:
                return self.send_json(400, {"error": "invalid_login_id"})
            with closing(psycopg2.connect(DSN)) as conn:
                with conn:
                    owner = require_access(conn, actor, bridge, login_id)
                    # A superuser's own native inventory cannot establish that
                    # another user's login has disappeared.
                    if owner != actor:
                        return self.send_json(409, {"error": "owner_session_required"})
                    base = provisioning_url(bridge)
                    req = Request(base + "/_matrix/provision/v3/whoami?" + urlencode({"user_id": owner}),
                                  headers={"Authorization": authorization})
                    with urlopen(req, timeout=12) as response:
                        data = json.load(response)
                    logins = data.get("logins") if isinstance(data, dict) else None
                    if not isinstance(logins, list) or any(
                        not isinstance(row, dict) or not isinstance(row.get("id"), str)
                        or not row["id"] for row in logins
                    ):
                        return self.send_json(502, {"error": "invalid_bridge_response"})
                    if any(row["id"] == login_id for row in logins):
                        return self.send_json(409, {"error": "account_still_connected"})
                    release(conn, actor, bridge, login_id)
                    with conn.cursor() as cur:
                        cur.execute("INSERT INTO matrix_lan_audit (actor_mxid,target_mxid,action) VALUES (%s,%s,%s)", (actor, owner, "bridge_account_release:" + bridge))
            return self.send_json(200, {"released": True})
        except PermissionError:
            return self.send_json(403, {"error": "forbidden"})
        except (RegistrationError, ValueError):
            return self.send_json(400, {"error": "invalid_request"})
        except (psycopg2.Error, OSError):
            return self.send_json(503, {"error": "backend_unavailable"})

    def do_POST(self):
        disconnect = re.fullmatch(r"/api/admin/bridge-accounts/(whatsapp|telegram)/confirm-disconnect", urlsplit(self.path).path)
        if disconnect:
            return self.confirm_bridge_disconnect(disconnect.group(1))
        sync = re.fullmatch(r"/api/admin/bridge-accounts/(whatsapp|telegram)/sync", urlsplit(self.path).path)
        if sync:
            return self.sync_bridge_accounts(sync.group(1))
        path = urlsplit(self.path).path
        restart = re.fullmatch(r"/api/admin/bridges/([a-z0-9]+)/restart", path)
        if restart:
            return self.restart_bridge(restart.group(1))
        if path not in ("/api/setup/register", "/api/auth/register", "/api/admin/invites"):
            return self.send_json(404, {"error": "not_found"})
        if not allowed(self.client_address[0]):
            return self.send_json(429, {"error": "rate_limited"})
        try:
            data = self.body()
            with psycopg2.connect(DSN) as conn:
                if path == "/api/admin/invites":
                    actor = self.superuser(conn)
                    token = create_invite(conn, actor, hours=data.get("hours", 24))
                    conn.commit()
                    return self.send_json(201, {"token": token})
                username, password = data.get("username"), data.get("password")
                if not isinstance(username, str) or not USER_RE.fullmatch(username):
                    raise RegistrationError("Invalid username")
                if not isinstance(password, str) or not 12 <= len(password) <= 256:
                    raise RegistrationError("Password must contain 12..256 characters")
                # Serialize account creation and DB claim to prevent bootstrap
                # races. The external Synapse operation is not transactional;
                # clean-install tests must cover failed/abandoned registration.
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (0x4D4C414E,))
                initialized = is_bootstrapped(conn)
                if path == "/api/setup/register" and initialized:
                    raise RegistrationError("Initial registration is closed")
                if path == "/api/auth/register" and not initialized:
                    raise RegistrationError("Initial registration required")
                if path == "/api/auth/register":
                    token = data.get("invite")
                    if not isinstance(token, str):
                        raise RegistrationError("Invitation required")
                    digest = hashlib.sha256(token.encode()).digest()
                    with conn.cursor() as cur:
                        cur.execute(
                            "SELECT 1 FROM matrix_lan_registration_invites "
                            "WHERE token_hash=%s AND consumed_at IS NULL "
                            "AND revoked_at IS NULL AND expires_at>now() FOR UPDATE",
                            (digest,),
                        )
                        if not cur.fetchone():
                            raise RegistrationError("Invalid or expired invitation")
                account = register_synapse(username, password)
                mxid = account["user_id"]
                if mxid != f"@{username}:{SERVER}":
                    raise RegistrationError("Unexpected Matrix user identity")
                if path == "/api/setup/register":
                    bootstrap_first_user(conn, mxid)
                else:
                    redeem_invite(conn, token, mxid)
                conn.commit()
                return self.send_json(201, {
                    "user_id": mxid, "access_token": account["access_token"],
                    "device_id": account.get("device_id"),
                })
        except (RegistrationError, ValueError, KeyError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
        except PermissionError:
            self.send_json(403, {"error": "forbidden"})
        except (psycopg2.Error, OSError):
            self.send_json(503, {"error": "backend_unavailable"})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8081"))), Handler).serve_forever()

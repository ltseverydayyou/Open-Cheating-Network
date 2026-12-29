import os
import json
import time
import asyncio
import signal
import urllib.parse
import uuid
import secrets
import hashlib
import unicodedata
import math
import re
from collections import deque
import tornado.httpclient
import tornado.ioloop
import tornado.web
import tornado.websocket
try:
    import adaptive_roaming as roaming
except ModuleNotFoundError as exc:
    if exc.name != "adaptive_roaming":
        raise
    class DefaultNetwork:
        @staticmethod
        def presence_delay():
            return 5.0

        @staticmethod
        def limited():
            return False

    roaming = DefaultNetwork()

CONFIG = {
    "max_username_length": 50,
    "max_message_length": 500,
    "heartbeat_timeout": 90,
    "max_game_name_length": 160,
    "max_executor_name_length": 80,
    "max_executor_version_length": 80,
    "max_device_name_length": 24,
    "max_group_name_length": 50,
    "max_group_members": 50,
    "max_groups_per_user": 20,
    "max_chat_history": 1000,
    "max_admin_dm_history": 1000,
    "max_mute_seconds": 30 * 24 * 60 * 60,
}

ADMIN_IDS = {
    11761417,
    530829101,
    817571515,
    1844177730,
    2624269701,
    2502806181,
    1594235217,
    2845101018,
    417995559,
    2064312726,
    9570736130,
    137002724,
    3572567805,
    126394602,
}

chat_accounts = {}
REACTIONS = frozenset(('like','heart','laugh','wow','sad','fire','check'))
connections = {}
user_data = {}
http_clients = {}

banned_users = set()
muted_until = {}
banned_hwids = set()
known_hwids = {}
admin_profiles = {}
group_chats = {}
chat_messages = {}
chat_message_order = deque()
admin_dm_history = deque(maxlen=CONFIG["max_admin_dm_history"])
STATE_FILE = os.environ.get("OCN_STATE_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "ocn_state.json")).strip()
STATE_SAVE_HANDLE = None

ROBLOX_USER_CACHE = {}
ROBLOX_USER_CACHE_TTL = 6 * 60 * 60
ROBLOX_GAME_CACHE = {}
ROBLOX_GAME_CACHE_TTL = 6 * 60 * 60
PRESENCE_UPDATE_DELAY = 5.0
PRESENCE_UPDATE_HANDLE = None

def sanitize_text(s, max_len=None):
    if s is None:
        return ""
    if not isinstance(s, str):
        s = str(s)
    cleaned_chars = []
    for ch in s:
        code = ord(ch)
        if 0xD800 <= code <= 0xDFFF:
            continue
        cleaned_chars.append(ch)
    cleaned = "".join(cleaned_chars)
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned

_q0 = 7
_q1 = (
    (117,112,110,110,108,121),(117,112,110,110,104),(109,104,110,110,118,123),
    (114,112,114,108),(106,111,112,117,114),(122,119,112,106),(126,108,123,105,104,106,114),
    (110,118,118,114),(123,121,104,117,117,128),(106,118,118,117),
    (117,110,110,104),(117,112,120,120,104),(117,120,120,104),
)
_q2 = (
    (107,112,107,107,128),(107,112,107,128),(107,112,107,107,112,117,110),(107,112,107,107,128,112,117,110),
    (119,108,107,118,119,111,112,115,108),(119,108,107,118,119,111,112,115,112,104),
    (119,108,107,118,119,111,112,115,112,106),(119,108,107,118),
    (108,119,122,123,108,112,117),(119,107,109),
)
_q3 = {"0":"o","1":"i","2":"z","3":"e","4":"a","5":"s","6":"g","7":"t","8":"b","9":"g","$":"s","@":"a","€":"e","£":"l"}

def _q4(items):
    return tuple("".join(chr(value - _q0) for value in row) for row in items)

_q5 = _q4(_q1)
_q6 = _q4(_q2)

_CONFUSABLES = {1072:"a",1077:"e",1086:"o",1088:"p",1089:"c",1093:"x",1110:"i",1112:"j",1109:"s",1091:"y",1281:"d",1211:"h",1231:"l",1307:"q",1309:"w",1141:"v",957:"v",953:"i",959:"o",961:"p",945:"a",949:"e",954:"k",964:"t",967:"x",965:"y",1010:"c",951:"n",956:"m",946:"b"}
GROUP_ICONS = frozenset(("users", "message-circle", "hash", "gamepad-2", "star", "shield"))
GROUP_BANNERS = frozenset(("none", "gradient", "waves", "grid"))
GROUP_PERMISSIONS = (
    "manage_group","manage_roles","manage_channels","invite_members","moderate_messages",
    "timeout_members","kick_members","ban_members","manage_automod","view_audit","send_messages","view_channels",
)
GROUP_MAX_ROLES = 20
GROUP_MAX_CHANNELS = 24
GROUP_MAX_AUDIT = 120
GROUP_MAX_AUTOMOD_WORDS = 32

def _moderation_normalize(value):
    return unicodedata.normalize("NFKD", sanitize_text(value or "", CONFIG["max_message_length"])).casefold().translate(_CONFUSABLES)

def _q7(value):
    text = _moderation_normalize(value)
    out = []
    for ch in text:
        if unicodedata.combining(ch):
            continue
        mapped = _q3.get(ch, ch)
        if mapped.isalpha():
            out.append(mapped)
    return "".join(out)

def _q10(value, terms):
    text = _moderation_normalize(value)
    tokens = []
    for ch in text:
        if unicodedata.combining(ch):
            continue
        mapped = _q3.get(ch, ch)
        if mapped.isalpha():
            tokens.append(mapped)
        else:
            tokens.append(None)
    if not tokens:
        return False

    for term in terms:
        if len(term) < 5:
            continue
        for start in range(len(tokens)):
            states = {0}
            for token in tokens[start:]:
                next_states = set()
                for matched in states:
                    if matched >= len(term):
                        return True
                    if token is None:
                        next_states.add(matched)
                        next_states.add(matched + 1)
                    elif token == term[matched]:
                        next_states.add(matched + 1)
                if len(term) in next_states:
                    return True
                states = next_states
                if not states:
                    break
    return False

def _q8(value):
    normalized = _q7(value)
    if not normalized:
        return None
    compact = re.sub(r"(.)\1+", r"\1", normalized)
    if any(term in normalized or re.sub(r"(.)\1+", r"\1", term) in compact for term in _q5):
        return 1
    if any(term in normalized or re.sub(r"(.)\1+", r"\1", term) in compact for term in _q6) or _q10(value, _q6):
        return 2
    return None

def _q9(handler, value):
    if _q8(value):
        handler.send_error_msg("Message blocked by NA Chat moderation", code="message_blocked")
        return False
    return True

def _validated_message(handler, value, max_length=None):
    if not isinstance(value, str):
        handler.send_error_msg("Message must be text", code="invalid_message")
        return None
    message = sanitize_text(value).strip()
    if not message or not any(not ch.isspace() and unicodedata.category(ch) not in ("Cc", "Cf", "Cs") for ch in message):
        handler.send_error_msg("Message cannot be empty", code="invalid_message")
        return None
    if len(message) > (max_length or CONFIG["max_message_length"]):
        handler.send_error_msg("Message is too long", code="message_too_long")
        return None
    if not _q9(handler, message):
        return None
    return message

def _valid_group_name(handler, value):
    name = _validated_message(handler, value, CONFIG["max_group_name_length"])
    if name is None:
        return None
    if any(unicodedata.category(ch) in ("Cc", "Cf") for ch in name) or "\n" in name:
        handler.send_error_msg("Group name contains unsupported characters", code="invalid_group_name")
        return None
    return name

def _group_icon(value):
    if isinstance(value, str) and value in GROUP_ICONS:
        return value
    return None

def _current_chat_session(handler):
    username = getattr(handler, "username", None)
    if not username:
        return None
    info = user_data.get(username)
    if not info or info.get("connection") is not handler or connections.get(username) is not handler:
        return None
    return info

def _rate_allow(handler, kind, limit, window):
    now = time.monotonic()
    info = _current_chat_session(handler)
    if info is None:
        return False
    limits = info.setdefault("chat_rate", {})
    recent = limits.setdefault(kind, deque())
    while recent and recent[0] <= now - window:
        recent.popleft()
    if len(recent) >= limit:
        handler.send_error_msg("Too many requests. Please wait a moment.", code="rate_limited", retryAfter=max(0.0, recent[0] + window - now))
        return False
    recent.append(now)
    return True

def _can_chat_write(handler):
    info = _current_chat_session(handler)
    if info is None:
        handler.send_error_msg("Not registered")
        return False
    if info.get("hidden"):
        handler.send_error_msg("Hidden users cannot send messages")
        return False
    if is_banned(handler.username) or is_hwid_banned(info.get("hwid")):
        handler.send_error_msg("You are banned from NA Chat")
        return False
    mute_info = get_mute_info(handler.username)
    if mute_info:
        remaining = int(max(0, mute_info["until"] - time.time()))
        message = f"You are muted in NA Chat ({remaining}s left)"
        if mute_info["reason"]:
            message += f" - {mute_info['reason']}"
        handler.send_error_msg(message, code="muted", until=mute_info["until"], reason=mute_info["reason"])
        return False
    return True

def _parse_mute_duration(raw, unit=None):
    if raw is None or raw == "":
        raw = 300
    if isinstance(raw, bool):
        return None
    multipliers = {"s":1,"sec":1,"second":1,"seconds":1,"m":60,"min":60,"minute":60,"minutes":60,"h":3600,"hour":3600,"hours":3600,"d":86400,"day":86400,"days":86400}
    if isinstance(raw, str):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([a-zA-Z]+)?\s*", raw)
        if not match:
            return None
        raw, suffix = match.groups()
        if suffix and unit:
            return None
        unit = suffix or unit
    if unit is not None and (not isinstance(unit,str) or unit.casefold() not in multipliers):
        return None
    try:
        value = float(raw) * multipliers.get(unit.casefold() if unit else "s", 1)
    except (ValueError,TypeError,OverflowError):
        return None
    if not math.isfinite(value) or value < 1 or value > CONFIG["max_mute_seconds"]:
        return None
    return int(math.ceil(value))

def normalize_chat_color(value, default="78AAFF"):
    text = sanitize_text(value or "", 16).strip().lstrip("#").upper()
    if len(text) == 6 and all(ch in "0123456789ABCDEF" for ch in text):
        return text
    return default

def normalize_optional_chat_color(value):
    if value is None:
        return None
    text = sanitize_text(value or "", 16).strip().lstrip("#").upper()
    if not text:
        return None
    if len(text) == 6 and all(ch in "0123456789ABCDEF" for ch in text):
        return text
    return None

ADMIN_SECRET = os.environ.get("ADMIN_KEY", "").strip()

def coerce_user_id(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if v.is_integer():
            return int(v)
        return None
    if isinstance(v, str):
        s = v.strip()
        if s.isdigit():
            return int(s)
    return None

def roblox_api_urls(url: str):
    parsed = urllib.parse.urlsplit(url)
    host = parsed.netloc.lower()
    subdomain = None
    for suffix in (".roblox.com", ".roproxy.com", ".rotunnel.com"):
        if host.endswith(suffix):
            subdomain = parsed.netloc[: -len(suffix)]
            break
    if not subdomain:
        return [url]
    return [
        urllib.parse.urlunsplit(parsed._replace(netloc=f"{subdomain}.roproxy.com")),
        urllib.parse.urlunsplit(parsed._replace(netloc=f"{subdomain}.rotunnel.com")),
        urllib.parse.urlunsplit(parsed._replace(netloc=f"{subdomain}.roblox.com")),
    ]

async def fetch_roblox_user(user_id: int):
    now = time.time()
    cached = ROBLOX_USER_CACHE.get(user_id)
    if cached and (now - cached.get("ts", 0)) < ROBLOX_USER_CACHE_TTL:
        return cached.get("name"), cached.get("displayName")

    url = f"https://users.roblox.com/v1/users/{int(user_id)}"
    http_client = tornado.httpclient.AsyncHTTPClient()
    for api_url in roblox_api_urls(url):
        try:
            request = tornado.httpclient.HTTPRequest(
                api_url,
                method="GET",
                connect_timeout=2.0,
                request_timeout=4.0,
                headers={"User-Agent": "NA-Chat/1.0"},
            )
            response = await http_client.fetch(request, raise_error=False)
            if response.code != 200:
                continue
            data = json.loads(response.body.decode("utf-8", errors="ignore"))
            name = sanitize_text(data.get("name") or "", CONFIG["max_username_length"])
            display = sanitize_text(data.get("displayName") or "", CONFIG["max_username_length"])
            if name:
                ROBLOX_USER_CACHE[user_id] = {"ts": time.time(), "name": name, "displayName": display}
                return name, display
        except Exception:
            pass

    return None, None

async def fetch_roblox_game(universe_id: int):
    universe_id = coerce_user_id(universe_id)
    if not universe_id or universe_id <= 0:
        return None, None

    now = time.time()
    cached = ROBLOX_GAME_CACHE.get(universe_id)
    if cached and (now - cached.get("ts", 0)) < ROBLOX_GAME_CACHE_TTL:
        return cached.get("name"), cached.get("rootPlaceId")

    url = f"https://games.roblox.com/v1/games?universeIds={int(universe_id)}"
    http_client = tornado.httpclient.AsyncHTTPClient()
    for api_url in roblox_api_urls(url):
        try:
            request = tornado.httpclient.HTTPRequest(
                api_url,
                method="GET",
                connect_timeout=2.0,
                request_timeout=4.0,
                headers={"User-Agent": "NA-Chat/1.0"},
            )
            response = await http_client.fetch(request, raise_error=False)
            if response.code != 200:
                continue
            payload = json.loads(response.body.decode("utf-8", errors="ignore"))
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
                continue
            item = rows[0]
            name = sanitize_text(item.get("name") or "", CONFIG["max_game_name_length"]).strip()
            root_place_id = coerce_user_id(item.get("rootPlaceId"))
            if name:
                ROBLOX_GAME_CACHE[universe_id] = {
                    "ts": time.time(),
                    "name": name,
                    "rootPlaceId": root_place_id,
                }
                return name, root_place_id
        except Exception:
            pass

    return None, None

async def fetch_roblox_user_by_name(username: str):
    query = sanitize_text(username or "", CONFIG["max_username_length"]).strip()
    if not query:
        return None, None, None
    url = "https://users.roblox.com/v1/usernames/users"
    body = json.dumps({"usernames": [query], "excludeBannedUsers": False}).encode("utf-8")
    http_client = tornado.httpclient.AsyncHTTPClient()
    for api_url in roblox_api_urls(url):
        try:
            request = tornado.httpclient.HTTPRequest(
                api_url,
                method="POST",
                body=body,
                connect_timeout=2.0,
                request_timeout=4.0,
                headers={"User-Agent": "NA-Chat/1.0", "Content-Type": "application/json"},
            )
            response = await http_client.fetch(request, raise_error=False)
            if response.code != 200:
                continue
            payload = json.loads(response.body.decode("utf-8", errors="ignore"))
            rows = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(rows, list) or not rows:
                continue
            item = rows[0] if isinstance(rows[0], dict) else {}
            user_id = coerce_user_id(item.get("id"))
            name = sanitize_text(item.get("name") or "", CONFIG["max_username_length"]).strip()
            display = sanitize_text(item.get("displayName") or "", CONFIG["max_username_length"]).strip()
            if user_id and name:
                ROBLOX_USER_CACHE[user_id] = {"ts": time.time(), "name": name, "displayName": display}
                return user_id, name, display
        except Exception:
            pass
    return None, None, None


def get_presented_identity(username, info):
    info = info if isinstance(info, dict) else {}
    if info.get("admin") and info.get("appearance_username"):
        return (
            sanitize_text(info.get("appearance_username") or username, CONFIG["max_username_length"]),
            sanitize_text(info.get("appearance_display_name") or "", CONFIG["max_username_length"]),
            coerce_user_id(info.get("appearance_user_id")) or info.get("user_id"),
        )
    return (
        sanitize_text(username or info.get("username") or "", CONFIG["max_username_length"]),
        sanitize_text(info.get("display_name") or "", CONFIG["max_username_length"]),
        info.get("user_id"),
    )

def get_admin_presentation(info):
    info = info if isinstance(info, dict) else {}
    privileged = bool(info.get("admin", False))
    disguised = bool(privileged and info.get("appearance_username"))
    return {
        "disguised": disguised,
        "show_tag": bool(privileged and info.get("show_admin_tag", True) and not disguised),
        "rainbow": bool(privileged and info.get("rainbow_messages", True) and not disguised),
    }

def _admin_profile_key(username=None, user_id=None):
    normalized_user_id = coerce_user_id(user_id)
    if normalized_user_id:
        return f"id:{normalized_user_id}"
    normalized_username = sanitize_text(username or "", CONFIG["max_username_length"]).strip().lower()
    if normalized_username:
        return f"name:{normalized_username}"
    return None

def get_admin_profile(username=None, user_id=None):
    user_key = _admin_profile_key(None, user_id)
    if user_key and isinstance(admin_profiles.get(user_key), dict):
        return dict(admin_profiles[user_key])
    name_key = _admin_profile_key(username, None)
    if name_key and isinstance(admin_profiles.get(name_key), dict):
        return dict(admin_profiles[name_key])
    return None

def save_admin_profile(username, info):
    if not isinstance(info, dict) or not info.get("admin"):
        return False
    user_id = coerce_user_id(info.get("user_id"))
    key = _admin_profile_key(username, user_id)
    if not key:
        return False

    appearance_username = sanitize_text(
        info.get("appearance_username") or info.get("_saved_appearance_username") or "",
        CONFIG["max_username_length"],
    ).strip()
    appearance_display_name = sanitize_text(
        info.get("appearance_display_name") or info.get("_saved_appearance_display_name") or "",
        CONFIG["max_username_length"],
    ).strip()
    appearance_user_id = coerce_user_id(
        info.get("appearance_user_id") or info.get("_saved_appearance_user_id")
    )

    profile = {
        "username": sanitize_text(username or info.get("username") or "", CONFIG["max_username_length"]).strip(),
        "user_id": user_id,
        "appearance_username": appearance_username or None,
        "appearance_display_name": appearance_display_name if appearance_username else None,
        "appearance_user_id": appearance_user_id if appearance_username else None,
        "show_admin_tag": info.get("show_admin_tag", True) is not False,
        "rainbow_messages": info.get("rainbow_messages", True) is not False,
    }
    changed = admin_profiles.get(key) != profile
    admin_profiles[key] = profile

    name_key = _admin_profile_key(username, None)
    if name_key and name_key != key:
        admin_profiles.pop(name_key, None)
    return changed

def refresh_user_presentation(username):
    info = user_data.get(username)
    if not isinstance(info, dict):
        return

    presented_username, presented_display_name, presented_user_id = get_presented_identity(username, info)
    presentation = get_admin_presentation(info)

    for record in chat_messages.values():
        if not isinstance(record, dict):
            continue
        if record.get("author_username", record.get("username")) != username:
            continue
        record["username"] = presented_username
        record["display_name"] = presented_display_name
        record["user_id"] = presented_user_id
        record["disguised"] = presentation["disguised"]
        record["show_admin_tag"] = presentation["show_tag"]
        record["rainbow_messages"] = presentation["rainbow"]

    changed_groups = []
    for group in group_chats.values():
        changed = False
        for message in group.get("messages", ()):
            if not isinstance(message, dict):
                continue
            author_username = message.get("authorUsername", message.get("author_username", message.get("from")))
            if author_username != username:
                continue
            message["from"] = presented_username
            message["displayName"] = presented_display_name
            message["userId"] = presented_user_id
            message["disguised"] = presentation["disguised"]
            message["showAdminTag"] = presentation["show_tag"]
            message["rainbowMessages"] = presentation["rainbow"]
            changed = True
        if changed:
            changed_groups.append(group)

    broadcast({"type": "chat_history", "messages": chat_history_snapshot()})
    for group in changed_groups:
        push_group_update(group)

def _reported_executor_label(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 40:
        return None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._+\-]{0,39}", value):
        return None
    value = " ".join(value.split())
    if not value or _q8(value):
        return None
    return value

def _visible_executor_label(info):
    if info.get("hidden") or info.get("executor_reported") is not True:
        return ""
    return _reported_executor_label(info.get("executor")) or ""

def _account_id(username):
    return str(user_data.get(username,{}).get("user_id") or "")

def _account(username):
    uid=_account_id(username)
    if not uid or not uid.isdigit():return None
    if uid not in chat_accounts and len(chat_accounts)>=20000:return None
    return chat_accounts.setdefault(uid,{"blocked":{},"favorites":{},"status":"","bio":""})

def _mutually_blocked(a,b):
    aid,bid=_account_id(a),_account_id(b)
    return bool(aid and bid and (bid in chat_accounts.get(aid,{}).get("blocked",{}) or aid in chat_accounts.get(bid,{}).get("blocked",{})))

def _canonical_online(target):
    value=str(target or "").strip().casefold()
    return next((name for name,info in user_data.items() if connections.get(name) is info.get("connection") and not info.get("hidden") and not info.get("appearance_username") and (name.casefold()==value or str(info.get("user_id"))==value)),None)

def _known_visible_target(requester,target):
    value=str(target or "").strip().casefold()
    online=_canonical_online(target)
    if online:
        return _account_id(online),online
    peers=chat_accounts.get(_account_id(requester),{}).get("dm_peers",{})
    for uid,name in peers.items():
        if value in (uid,name.casefold()):
            return uid,name
    def resolve(records):
        for record in reversed(records):
            if record.get("deleted") or record.get("disguised"):continue
            username=record.get("from",record.get("username"))
            uid=record.get("userId",record.get("user_id"))
            author=record.get("authorUsername",record.get("author_username",username))
            aid=record.get("authorUserId",record.get("author_user_id",uid))
            if isinstance(username,str) and username==author and uid==aid and isinstance(uid,int) and uid>0 and value in (username.casefold(),str(uid)):
                return str(uid),username
        return None
    if not user_data.get(requester,{}).get("hidden"):
        match=resolve([chat_messages[mid] for mid in chat_message_order if mid in chat_messages])
        if match:return match
    for group in group_chats.values():
        if requester not in group["members"]:continue
        for cid in ["general"]+list(group["channels"]):
            if _group_can_view(group,requester,cid) and (cid=="general" or _group_features_v5(requester)):
                match=resolve(list(_group_channel(group,cid)["messages"]))
                if match:return match
    return None

def _remember_dm_peer(requester,other):
    acct=_account(requester);uid=_account_id(other)
    if not acct or not uid.isdigit():return
    peers=acct.setdefault("dm_peers",{})
    if peers.get(uid)==other:return
    if len(peers)>=100 and uid not in peers:peers.pop(next(iter(peers)))
    peers[uid]=other
    schedule_state_save()

def _profile(username):
    info=user_data[username]; saved=chat_accounts.get(_account_id(username),{})
    return {"username":username,"userId":info.get("user_id"),"displayName":info.get("display_name") or username,
        "status":saved.get("status",""),"bio":saved.get("bio","")}

def _profile_text(value,limit):
    if not isinstance(value,str) or len(value)>limit or any(unicodedata.category(c) in ("Cc","Cf","Cs") for c in value) or re.search(r"[a-z][a-z0-9+.-]*://|https?\s*:|www\.|\b[a-z0-9-]+\.(?:com|net|org|io|gg|ru|dev|app|info|me|co)\b|[<>]",value,re.I) or _q8(value):return None
    return value.strip()

def _message_extra(record,viewer=None):
    raw=record.get("_reaction_users",{});uid=_account_id(viewer)
    return {"reactions":{key:{"count":len(ids),"own":uid in ids} for key,ids in raw.items() if key in REACTIONS and isinstance(ids,list) and ids},"pinned":record.get("pinned") is True}

def _message_view(record,viewer=None):
    return dict({k:v for k,v in record.items() if k!="_reaction_users"},**_message_extra(record,viewer))

def _resolve_message_scope(client,data):
    name=client.username;gid=str(data.get("groupId") or "");cid=str(data.get("channelId") or "general")
    if not gid:
        if cid!="general" or user_data[name].get("hidden"):return None
        return None,"general",[chat_messages[i] for i in chat_message_order if i in chat_messages and not chat_messages[i].get("deleted")]
    group=group_chats.get(gid)
    if not group or not _group_can_view(group,name,cid) or cid!="general" and not _group_features_v5(name):return None
    return group,cid,list(_group_channel(group,cid)["messages"])

def _scope_recipients(group,cid):
    if not group:return [name for name in connections if not user_data.get(name,{}).get("hidden")]
    return [name for name in group["members"] if _group_can_view(group,name,cid) and (cid=="general" or _group_features_v5(name))]

def _mention_notifications(sender,message,mid,group=None,cid="general"):
    if user_data.get(sender,{}).get("appearance_username"):return
    targets=set()
    for token in re.findall(r"(?<![A-Za-z0-9_])@([A-Za-z0-9_]{1,32})",message)[:12]:
        name=_canonical_online(token)
        if name and name!=sender and not _mutually_blocked(sender,name):targets.add(name)
    for name in targets.intersection(_scope_recipients(group,cid)):
        send_to_user(name,{"type":"mention","from":sender,"messageId":mid,"groupId":group["id"] if group else None,"channelId":cid if group else None})

def _send_block_list(client):
    acct=_account(client.username)
    client.send({"type":"block_list","users":[{"userId":int(uid),"username":name} for uid,name in (acct or {}).get("blocked",{}).items()]})

def _chat_extension(client,data):
    kind=data.get("type");name=client.username;info=user_data[name]
    if info.get("hidden") and kind not in ("set_user_blocked","get_block_list"):
        client.send_error_msg("Feature unavailable while hidden",code="chat_feature_invalid");return
    if kind=="get_block_list":
        _send_block_list(client);return
    if not _rate_allow(client,"chat_extension",20,10.0):return
    def error(msg="Invalid request",code="chat_feature_invalid"):client.send_error_msg(msg,code=code)
    if kind=="set_user_blocked":
        acct=_account(name); target=data.get("target");blocked=data.get("blocked")
        if acct is None or not isinstance(blocked,bool):return error()
        known=_known_visible_target(name,target) if blocked else None
        uid,other=known if known else (str(target or ""),None)
        if blocked:
            if not other or uid==_account_id(name) or not uid.isdigit() or len(acct["blocked"])>=200 and uid not in acct["blocked"]:return error()
            acct["blocked"][uid]=other
        else:
            if not uid.isdigit():
                uid=next((k for k,v in acct["blocked"].items() if v.casefold()==str(target).casefold()),"")
            acct["blocked"].pop(uid,None)
        schedule_state_save();_send_block_list(client);return
    if kind=="profile_update":
        acct=_account(name)
        if acct is None:return error()
        status=_profile_text(data.get("status",acct["status"]),80);bio=_profile_text(data.get("bio",acct["bio"]),240)
        if status is None or bio is None:return error("Profile text not allowed","profile_blocked")
        acct.update(status=status,bio=bio);schedule_state_save();client.send({"type":"profile_updated","profile":_profile(name)});return
    if kind=="profile_get":
        other=_canonical_online(data.get("target"))
        if not other or _mutually_blocked(name,other):return error("Profile unavailable")
        client.send({"type":"user_profile","profile":_profile(other)});return
    if kind in ("message_reaction","message_pin","message_search"):
        scope=_resolve_message_scope(client,data)
        if scope is None:return error("Conversation unavailable")
        group,cid,records=scope;gid=group["id"] if group else None
        if kind=="message_search":
            query=data.get("query")
            if not isinstance(query,str) or not 1<=len(query.strip())<=100:return error()
            matches=[r for r in reversed(records) if (r.get("pinned") is True if query.strip().casefold()=="is:pinned" else query.strip().casefold() in r.get("message","").casefold())][:30]
            rows=[_message_view(r,name) if group else _chat_payload(r,"chat",name) for r in matches]
            client.send({"type":"search_results","query":query,"groupId":gid,"channelId":cid if group else None,"messages":rows});return
        mid=data.get("messageId")
        rec=next((r for r in records if r.get("messageId",r.get("message_id"))==mid),None)
        if not rec or not _can_chat_write(client) or group and not _group_can_send(group,name,cid):return error("Message unavailable")
        if kind=="message_reaction":
            key=data.get("reaction");uid=_account_id(name)
            if not isinstance(key,str) or key not in REACTIONS or not uid:return error()
            raw=rec.setdefault("_reaction_users",{});ids=raw.setdefault(key,[])
            if uid in ids:ids.remove(uid)
            elif len(ids)<100:ids.append(uid)
            else:return error("Reaction limit reached")
            event="reaction_updated"
        else:
            allowed=_group_permissions(group,name)["moderate_messages"] if group else info.get("admin")
            if not allowed or not isinstance(data.get("pinned"),bool):return error("Missing pin permission")
            if data["pinned"] and sum(r.get("pinned") is True for r in records)>=20 and not rec.get("pinned"):return error("Pin limit reached")
            rec["pinned"]=data["pinned"];event="pin_updated"
        for recipient in _scope_recipients(group,cid):
            send_to_user(recipient,{"type":event,"messageId":mid,"groupId":gid,"channelId":cid if group else None,**_message_extra(rec,recipient)})
        schedule_state_save();return
    if kind=="channel_favorite":
        acct=_account(name);gid=str(data.get("groupId") or "");cid=str(data.get("channelId") or "general");group=group_chats.get(gid)
        if not acct or not group or not _group_can_view(group,name,cid) or cid!="general" and not _group_features_v5(name) or not isinstance(data.get("favorite"),bool):return error()
        if gid not in acct["favorites"] and len(acct["favorites"])>=20:return error("Favorite group limit reached")
        ids=acct["favorites"].setdefault(gid,[])
        ids[:]=[saved for saved in ids if _group_channel(group,saved)]
        if data["favorite"] and cid not in ids and len(ids)<25:ids.append(cid)
        elif not data["favorite"] and cid in ids:ids.remove(cid)
        schedule_state_save();client.send({"type":"group_updated","group":group_snapshot(group,viewer=name)});return
    if kind in ("group_invite_code_create","group_invite_code_revoke"):
        group,_=_group_actor(client,data,"invite_members",write=True,rate=True)
        if not group:return
        codes=group.setdefault("invite_codes",{}); now=time.time()
        for code,row in list(codes.items()):
            if row["expiresAt"]<=now or row["uses"]>=row["maxUses"]:codes.pop(code,None)
        if kind=="group_invite_code_create":
            duration=_parse_mute_duration(data.get("duration",3600));uses=data.get("maxUses",1)
            if not duration or not isinstance(uses,int) or isinstance(uses,bool) or not 1<=uses<=50 or len(codes)>=20 or duration>7*86400:return error("Invalid invite limits")
            code=secrets.token_urlsafe(16);codes[code]={"code":code,"expiresAt":now+duration,"maxUses":uses,"uses":0,"by":name}
        else:
            code=data.get("code")
            if not isinstance(code,str) or code not in codes or name!=group["owner"] and codes[code]["by"]!=name:return error("Invite unavailable")
            codes.pop(code)
        schedule_state_save();push_group_update(group);return
    if kind=="group_invite_code_redeem":
        code=data.get("code")
        if not isinstance(code,str) or len(code)>64 or not _can_chat_write(client):return error("Invite unavailable")
        group=next((g for g in group_chats.values() if code in g.get("invite_codes",{})),None)
        if not group:return error("Invite unavailable")
        row=group["invite_codes"][code]
        if row["expiresAt"]<=time.time() or row["uses"]>=row["maxUses"] or row["by"] not in group["members"] or not _group_permissions(group,row["by"])["invite_members"] or name in group["members"] or name.casefold() in {v.casefold() for v in group["bans"]} or len(group["members"])>=CONFIG["max_group_members"] or sum(name in g["members"] for g in group_chats.values())>=CONFIG["max_groups_per_user"]:return error("Invite unavailable")
        if _mutually_blocked(name,row["by"]):return error("Invite unavailable")
        group["members"].add(name);group["pending"].discard(name);row["uses"]+=1
        push_group_update(group);schedule_state_save();return

def get_user_list():
    result = []
    for u, d in user_data.items():
        if connections.get(u) is not d.get("connection"):
            continue
        if d.get("hidden", False):
            continue
        activity_hidden = bool(d.get("activity_hidden", False))
        username, display_name, presented_user_id = get_presented_identity(u, d)
        game_status = sanitize_text(d.get("game_status") or "", CONFIG["max_game_name_length"])
        result.append(
            {
                "username": username,
                "displayName": display_name,
                "userId": presented_user_id,
                "admin": bool(d.get("admin", False)),
                "showAdminTag": get_admin_presentation(d)["show_tag"],
                "rainbowMessages": get_admin_presentation(d)["rainbow"],
                "chatColor": normalize_chat_color(d.get("chat_color")),
                "chatColor2": normalize_optional_chat_color(d.get("chat_color2")),
                "game": "Game: Hidden" if activity_hidden else game_status,
                "experienceName": "" if activity_hidden else sanitize_text(d.get("experience_name") or "", CONFIG["max_game_name_length"]),
                "subplaceName": "" if activity_hidden else sanitize_text(d.get("subplace_name") or "", CONFIG["max_game_name_length"]),
                "placeId": None if activity_hidden else d.get("place_id"),
                "jobId": None if activity_hidden else d.get("job_id"),
                "executor": _visible_executor_label(d),
                "executorReported": bool(_visible_executor_label(d)),
                "executorVersion": "",
                "device": sanitize_text(d.get("device") or "", CONFIG["max_device_name_length"]),
            }
        )
    return result

def get_user_list_admin():
    result = []
    for u, d in user_data.items():
        if connections.get(u) is not d.get("connection"):
            continue
        username, display_name, presented_user_id = get_presented_identity(u, d)
        game_status = sanitize_text(d.get("game_status") or "", CONFIG["max_game_name_length"])
        result.append(
            {
                "username": username,
                "displayName": display_name,
                "userId": presented_user_id,
                "canonicalUsername": sanitize_text(u, CONFIG["max_username_length"]),
                "canonicalUserId": d.get("user_id"),
                "disguised": bool(d.get("admin") and d.get("appearance_username")),
                "admin": bool(d.get("admin", False)),
                "showAdminTag": get_admin_presentation(d)["show_tag"],
                "rainbowMessages": get_admin_presentation(d)["rainbow"],
                "chatColor": normalize_chat_color(d.get("chat_color")),
                "chatColor2": normalize_optional_chat_color(d.get("chat_color2")),
                "hidden": bool(d.get("hidden", False)),
                "activityHidden": bool(d.get("activity_hidden", False)),
                "game": game_status,
                "experienceName": sanitize_text(d.get("experience_name") or "", CONFIG["max_game_name_length"]),
                "subplaceName": sanitize_text(d.get("subplace_name") or "", CONFIG["max_game_name_length"]),
                "placeId": d.get("place_id"),
                "jobId": d.get("job_id"),
                "executor": _visible_executor_label(d),
                "executorReported": bool(_visible_executor_label(d)),
                "executorVersion": "",
                "device": sanitize_text(d.get("device") or "", CONFIG["max_device_name_length"]),
            }
        )
    return result

def is_banned(username: str) -> bool:
    if not username:
        return False
    return username.lower() in banned_users

def ban_user(username: str):
    if username:
        banned_users.add(username.lower())

def unban_user(username: str):
    if username:
        banned_users.discard(username.lower())

def get_ban_list():
    return sorted(banned_users)

def normalize_hwid(value):
    if value is None:
        return None
    try:
        raw = str(value).strip()
    except Exception:
        return None
    if not raw:
        return None
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()

def remember_hwid(username: str, hwid_hash, user_id=None):
    if not username or not hwid_hash:
        return False
    key = username.lower()
    previous = known_hwids.get(key)
    previous_hash = previous.get("hwid") if isinstance(previous, dict) else previous
    previous_name = previous.get("username") if isinstance(previous, dict) else None
    previous_user_id = coerce_user_id(previous.get("user_id")) if isinstance(previous, dict) else None
    normalized_user_id = coerce_user_id(user_id)
    changed = previous_hash != hwid_hash or previous_name != username or previous_user_id != normalized_user_id
    known_hwids[key] = {"username": username, "hwid": hwid_hash, "user_id": normalized_user_id}
    return changed

def get_hwid_identity_binding(hwid_hash):
    if not hwid_hash:
        return None
    for entry in known_hwids.values():
        if not isinstance(entry, dict) or entry.get("hwid") != hwid_hash:
            continue
        user_id = coerce_user_id(entry.get("user_id"))
        if user_id:
            return {
                "username": sanitize_text(entry.get("username") or "", CONFIG["max_username_length"]),
                "user_id": user_id,
            }
    return None

def character_appearance_user_id(value):
    text = sanitize_text(value or "", 1024).strip()
    if not text:
        return None
    try:
        parsed = urllib.parse.urlsplit(text)
        query = urllib.parse.parse_qs(parsed.query)
    except Exception:
        return None
    for key, values in query.items():
        if str(key).lower() != "userid" or not isinstance(values, list):
            continue
        for item in values:
            user_id = coerce_user_id(item)
            if user_id and user_id > 0:
                return user_id
    return None

async def verify_registration_identity(user_id, hwid_hash, character_appearance):
    appearance_url_user_id = character_appearance_user_id(character_appearance)

    if not appearance_url_user_id or appearance_url_user_id <= 0:
        return False, "Missing/invalid CharacterAppearance userId"
    if int(user_id) != appearance_url_user_id:
        return False, "Roblox identity properties do not match"

    binding = get_hwid_identity_binding(hwid_hash)
    if binding and binding["user_id"] == int(user_id):
        return True, "device_binding"
    if binding:
        return True, "device_alias"
    return True, "roblox_profile"

def get_known_hwid(target: str):
    value = sanitize_text(target or "", 128).strip()
    if not value:
        return None
    lower = value.lower()
    if len(lower) == 64 and all(ch in "0123456789abcdef" for ch in lower):
        return lower
    if 8 <= len(lower) < 64 and all(ch in "0123456789abcdef" for ch in lower):
        matches = [digest for digest in banned_hwids if digest.startswith(lower)]
        if len(matches) == 1:
            return matches[0]
    entry = known_hwids.get(lower)
    if isinstance(entry, dict):
        digest = entry.get("hwid")
    else:
        digest = entry
    if isinstance(digest, str) and len(digest) == 64:
        return digest.lower()
    resolved = find_online_username(value)
    if resolved:
        info = user_data.get(resolved, {})
        digest = info.get("hwid")
        if isinstance(digest, str) and len(digest) == 64:
            return digest.lower()
    return None

def is_hwid_banned(hwid_hash) -> bool:
    return bool(hwid_hash and hwid_hash in banned_hwids)

def get_hwid_ban_list():
    aliases = {}
    for entry in known_hwids.values():
        if isinstance(entry, dict):
            digest = entry.get("hwid")
            username = sanitize_text(entry.get("username") or "", CONFIG["max_username_length"]).strip()
        else:
            digest = entry
            username = ""
        if isinstance(digest, str) and digest in banned_hwids and username:
            aliases.setdefault(digest, []).append(username)
    out = []
    for digest in sorted(banned_hwids):
        users = sorted(set(aliases.get(digest, [])), key=str.lower)
        out.append({
            "fingerprint": digest[:16],
            "users": users,
        })
    return out

def get_admin_state():
    return {
        "type": "admin_state",
        "banned": get_ban_list(),
        "muted": get_mute_list(),
        "hwidBanned": get_hwid_ban_list(),
    }

def get_mute_info(username: str):
    if not username:
        return None
    key = username.lower()
    entry = muted_until.get(key)
    if not entry:
        return None
    if isinstance(entry, dict):
        until = entry.get("until")
        reason = entry.get("reason") or ""
    else:
        until = entry
        reason = ""
    try:
        until_val = float(until)
    except Exception:
        muted_until.pop(key, None)
        return None
    now = time.time()
    if now >= until_val:
        muted_until.pop(key, None)
        return None
    return {"until": until_val, "reason": str(reason)}

def mute_user(username: str, duration_seconds: float, reason: str = ""):
    if not username:
        return
    try:
        duration = float(duration_seconds)
    except Exception:
        duration = 0.0
    if duration <= 0:
        unmute_user(username)
        return
    muted_until[username.lower()] = {"until": time.time() + duration, "reason": sanitize_text(reason or "", 200)}

def unmute_user(username: str):
    if username:
        muted_until.pop(username.lower(), None)

def get_mute_list():
    now = time.time()
    out = []
    for name, entry in list(muted_until.items()):
        until = entry.get("until") if isinstance(entry, dict) else entry
        reason = entry.get("reason") if isinstance(entry, dict) else ""
        if until and until > now:
            out.append({"username": name, "until": until, "reason": sanitize_text(reason or "", 200)})
        else:
            muted_until.pop(name, None)
    return out

def broadcast(obj, exclude=None):
    payload = dict(obj)
    payload.setdefault("timestamp", time.time())
    msg = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
    for name, ws in list(connections.items()):
        if exclude and name == exclude:
            continue
        try:
            ws.write_message(msg)
        except Exception:
            pass

def broadcast_admin(obj):
    payload = dict(obj)
    payload.setdefault("timestamp", time.time())
    for name, ws in list(connections.items()):
        info = user_data.get(name) or {}
        if info.get("connection") is not ws or not info.get("admin"):
            continue
        try:
            ws.write_message(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        except Exception:
            pass

def send_to_user(username, obj):
    ws = connections.get(username)
    if not ws:
        return False
    payload = dict(obj)
    payload.setdefault("timestamp", time.time())
    try:
        ws.write_message(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        return True
    except Exception:
        return False

def find_online_username(target):
    if target is None:
        return None
    value = str(target).strip()
    if not value:
        return None
    value_lower = value.lower()
    for name, info in user_data.items():
        appearance_name = sanitize_text(info.get("appearance_username") or "", CONFIG["max_username_length"]).strip().lower()
        appearance_user_id = coerce_user_id(info.get("appearance_user_id"))
        if (
            name.lower() == value_lower
            or str(info.get("user_id")) == value
            or (appearance_name and appearance_name == value_lower)
            or (appearance_user_id and str(appearance_user_id) == value)
        ):
            return name
    return None

def _trim_chat_history():
    limit = max(100, int(CONFIG.get("max_chat_history") or 1000))
    while len(chat_message_order) > limit:
        message_id = chat_message_order.popleft()
        chat_messages.pop(message_id, None)

def _chat_reply_snapshot(record):
    if not isinstance(record, dict) or record.get("deleted"):
        return None
    return {
        "messageId": record.get("message_id"),
        "username": record.get("username"),
        "displayName": record.get("display_name") or "",
        "userId": record.get("user_id"),
        "message": record.get("message") or "",
        "edited": bool(record.get("edited", False)),
    }

def _chat_payload(record, event_type="chat", viewer=None):
    return {
        "type": event_type,
        "messageId": record.get("message_id"),
        "username": record.get("username"),
        "displayName": record.get("display_name") or "",
        "message": record.get("message") or "",
        "timestamp": record.get("timestamp"),
        "userId": record.get("user_id"),
        "authorUsername": record.get("author_username", record.get("username")),
        "authorUserId": record.get("author_user_id", record.get("user_id")),
        "admin": bool(record.get("admin", False)),
        "disguised": bool(record.get("disguised", False)),
        "showAdminTag": bool(record.get("show_admin_tag", False)),
        "rainbowMessages": bool(record.get("rainbow_messages", False)),
        "game": record.get("game") or "",
        "chatColor": normalize_chat_color(record.get("chat_color")),
        "chatColor2": normalize_optional_chat_color(record.get("chat_color2")),
        "reply": record.get("reply"),
        "edited": bool(record.get("edited", False)),
        "editedAt": record.get("edited_at"),
        **_message_extra(record,viewer),
    }

def _chat_record_owned_by(record, info):
    if not isinstance(record, dict) or not isinstance(info, dict):
        return False
    author_user_id = record.get("author_user_id", record.get("user_id"))
    author_username = record.get("author_username", record.get("username"))
    return author_user_id == info.get("user_id") and author_username == info.get("username")

def _chat_record_can_modify(record, info):
    if not isinstance(record, dict) or not isinstance(info, dict):
        return False
    return _chat_record_owned_by(record, info) or bool(info.get("admin", False))

def _group_reply_snapshot(record):
    if not isinstance(record, dict):
        return None
    return {
        "messageId": record.get("messageId"),
        "username": record.get("from"),
        "displayName": record.get("displayName") or "",
        "userId": record.get("userId"),
        "message": record.get("message") or "",
        "edited": bool(record.get("edited")),
    }

def _group_permission_map(value=None):
    value = value if isinstance(value, dict) else {}
    return {key: value.get(key) is True for key in GROUP_PERMISSIONS}

def _group_everyone():
    return {"id":"everyone","name":"Everyone","color":"9BA7B8","position":0,"permissions":_group_permission_map({"send_messages":True,"view_channels":True}),"fixed":True}

def _group_init(group):
    group.setdefault("description","")
    group.setdefault("banner","none")
    group.setdefault("bannerColor","263448")
    group.setdefault("roles",{"everyone":_group_everyone()})
    group["roles"].setdefault("everyone",_group_everyone())
    group.setdefault("member_roles",{})
    group.setdefault("channels",{})
    group.setdefault("automod",{"words":[],"spamEnabled":False,"spamLimit":6})
    group.setdefault("audit",deque(maxlen=GROUP_MAX_AUDIT))
    group.setdefault("bans",{})
    group.setdefault("timeouts",{})
    return group

def _group_features_v5(username):
    return user_data.get(username,{}).get("group_features_v5") is True

def _group_role_ids(group, username):
    _group_init(group)
    return ["everyone"] + [role for role in group["member_roles"].get(username,[]) if role!="everyone" and role in group["roles"]]

def _group_permissions(group, username):
    if username not in group["members"]:
        return _group_permission_map()
    if username == group["owner"]:
        return {key:True for key in GROUP_PERMISSIONS}
    result = _group_permission_map()
    for role_id in _group_role_ids(group,username):
        for key,value in group["roles"][role_id]["permissions"].items():
            if key in result and value is True:
                result[key]=True
    return result

def _group_rank(group, username):
    if username == group["owner"]:
        return 1000000
    return max((int(group["roles"][rid].get("position",0)) for rid in _group_role_ids(group,username)),default=0)

def _group_role_control(group, actor, role):
    if actor==group["owner"]:
        return True
    if role.get("id") in _group_role_ids(group,actor) or int(role.get("position",0))>=_group_rank(group,actor):
        return False
    held=_group_permissions(group,actor)
    return all(not value or held.get(key) for key,value in role.get("permissions",{}).items())

def _group_target_control(group, actor, target):
    return actor!=target and target!=group["owner"] and (actor==group["owner"] or _group_rank(group,target)<_group_rank(group,actor))

def _group_timeout(group, username):
    _group_init(group)
    item=group["timeouts"].get(username)
    if not item:
        return None
    if item.get("until",0)<=time.time():
        group["timeouts"].pop(username,None)
        return None
    return item

def _group_channel(group, channel_id):
    _group_init(group)
    if channel_id=="general":
        return {"id":"general","name":"general","category":"","private":False,"roleIds":[],"memberNames":[],"messages":group["messages"],"fixed":True}
    return group["channels"].get(channel_id)

def _group_can_view(group, username, channel_id):
    channel=_group_channel(group,channel_id)
    if channel is None or username not in group["members"]:
        return False
    if username==group["owner"]:
        return True
    if not _group_permissions(group,username)["view_channels"]:
        return False
    if not channel["private"]:
        return True
    return username in channel["memberNames"] or bool(set(_group_role_ids(group,username)).intersection(channel["roleIds"]))

def _group_can_send(group, username, channel_id):
    return _group_can_view(group,username,channel_id) and _group_permissions(group,username)["send_messages"] and not _group_timeout(group,username)

def _group_record(group, message_id, channel_id="general"):
    channel=_group_channel(group,channel_id)
    if not channel:
        return None
    return next((record for record in channel["messages"] if record.get("messageId")==message_id),None)

def _group_owned_by(record, info):
    if not isinstance(record, dict) or not isinstance(info, dict):
        return False
    return record.get("authorUsername",record.get("from"))==info.get("username") and record.get("authorUserId",record.get("userId"))==info.get("user_id")

def _group_emit(group, payload, channel_id="general"):
    for member in tuple(group["members"]):
        if _group_can_view(group,member,channel_id) and (channel_id=="general" or _group_features_v5(member)):
            send_to_user(member,_message_view(payload,member))

def _group_edit_payload(group, record, channel_id="general"):
    payload=dict(record)
    payload.update({"type":"group_message_edited" if channel_id=="general" else "group_channel_message_edited",
        "groupId":group["id"],"groupName":group["name"],"channelId":channel_id,"username":record.get("from")})
    return payload

def _group_audit(group, action, actor, target=None, channel_id=None):
    record={"action":action,"actor":actor,"target":sanitize_text(target or "",80),"timestamp":time.time()}
    if channel_id:
        record["channelId"]=channel_id
    _group_init(group)["audit"].append(record)

def _group_channel_snapshot(group, username, channel):
    return {"id":channel["id"],"name":channel["name"],"category":channel.get("category",""),"private":channel["private"],
        "roleIds":list(channel["roleIds"]),"memberNames":list(channel["memberNames"]),
        "messages":[_message_view(r,username) for r in channel["messages"]],"position":channel.get("position",0),"canSend":bool(_group_can_send(group,username,channel["id"])),
        "fixed":channel["id"]=="general"}

def group_snapshot(group, include_history=True, viewer=None):
    _group_init(group)
    common={"id":group["id"],"name":group["name"],"owner":group["owner"],
        "memberCount":len(group["members"]),"icon":_group_icon(group.get("icon")) or "users",
        "color":normalize_chat_color(group.get("color")),"description":group["description"],
        "banner":group["banner"],"bannerColor":group["bannerColor"],"createdAt":group["created_at"]}
    if not include_history or viewer not in group["members"]:
        return dict(common,members=[],messages=[],channels=[])
    if not _group_features_v5(viewer):
        return dict(common,members=sorted(group["members"],key=str.lower),
            messages=[_message_view(r,viewer) for r in group["messages"]] if _group_can_view(group,viewer,"general") else [])
    perms=_group_permissions(group,viewer)
    channels=[]
    for cid in ["general"]+sorted(group["channels"],key=lambda cid:(group["channels"][cid].get("category","").casefold(),group["channels"][cid].get("position",1000),cid)):
        if _group_can_view(group,viewer,cid):
            channels.append(_group_channel_snapshot(group,viewer,_group_channel(group,cid)))
    roles=sorted(group["roles"].values(),key=lambda role:(role["position"],role["id"]))
    profiles={}
    for name in group["members"]:
        d=user_data.get(name)
        if not user_data.get(viewer,{}).get("hidden") and d and connections.get(name) is d.get("connection") and not d.get("hidden") and not d.get("appearance_username"):
            profiles[name]={"userId":d.get("user_id"),"displayName":d.get("display_name") or name}
    snapshot=dict(common,memberProfiles=profiles,members=sorted(group["members"],key=str.lower),
        messages=[_message_view(r,viewer) for r in group["messages"]] if _group_can_view(group,viewer,"general") else [],
        roles=roles,memberRoles={name:_group_role_ids(group,name)[1:] for name in sorted(group["members"],key=str.lower)},
        permissions=perms,channels=channels)
    snapshot["favorites"]=[cid for cid in (chat_accounts.get(_account_id(viewer),{}).get("favorites",{}).get(group["id"],[])) if _group_can_view(group,viewer,cid)]
    if perms["invite_members"]:
        snapshot["inviteCodes"]=[row for row in group.get("invite_codes",{}).values() if row["expiresAt"]>time.time() and row["uses"]<row["maxUses"] and (viewer==group["owner"] or row["by"]==viewer)]
    if perms["manage_automod"]:
        snapshot["automod"]=dict(group["automod"])
    if perms["invite_members"]:
        snapshot["pending"]=sorted(group.get("pending",set()),key=str.lower)
    if perms["view_audit"]:
        snapshot["audit"]=[row for row in group["audit"] if viewer==group["owner"] or ((not row.get("channelId") or _group_can_view(group,viewer,row["channelId"])) and (perms["invite_members"] or row.get("action") not in ("member_invite","invite_revoke")))]
    if perms["ban_members"]:
        snapshot["bans"]=list(group["bans"].values())
    if perms["timeout_members"]:
        snapshot["timeouts"]=[dict(item) for name in list(group["timeouts"]) if (item:=_group_timeout(group,name))]
    self_timeout=_group_timeout(group,viewer)
    if self_timeout:
        snapshot["selfTimeout"]=dict(self_timeout)
    return snapshot

def groups_for_user(username):
    return [group_snapshot(group,viewer=username) for group in group_chats.values() if username in group["members"]]

def pending_groups_for_user(username):
    return [group_snapshot(group,False) for group in group_chats.values() if username in group.get("pending",set())]

def push_group_update(group):
    for member in tuple(group["members"]):
        send_to_user(member,{"type":"group_updated","group":group_snapshot(group,viewer=member)})

def _group_actor(handler,data,permission=None,write=False,rate=False):
    if write and not _can_chat_write(handler):
        return None,None
    info=_current_chat_session(handler)
    if not info:
        handler.send_error_msg("Not registered")
        return None,None
    group=group_chats.get(sanitize_text(data.get("groupId") or "",64))
    if not group or handler.username not in group["members"]:
        handler.send_error_msg("Group chat not found",code="group_not_found")
        return None,None
    _group_init(group)
    if write and (timeout:=_group_timeout(group,handler.username)):
        handler.send_error_msg("You are timed out in this group",code="group_timed_out",until=timeout["until"],reason=timeout.get("reason",""))
        return None,None
    if permission and not _group_permissions(group,handler.username).get(permission):
        handler.send_error_msg("You do not have permission for this action",code="group_permission_denied")
        return None,None
    if rate and not _rate_allow(handler,"group_manage",16,15.0):
        return None,None
    return group,info

def _group_valid_permissions(handler,value):
    if not isinstance(value,dict) or any(key not in GROUP_PERMISSIONS or not isinstance(flag,bool) for key,flag in value.items()):
        handler.send_error_msg("Invalid role permissions",code="group_role_invalid")
        return None
    return _group_permission_map(value)

def _group_grant_allowed(group,actor,permissions):
    held=_group_permissions(group,actor)
    return actor==group["owner"] or all(not value or held.get(key) for key,value in permissions.items())

def _group_valid_position(value):
    if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or int(value)!=value or not 1<=int(value)<=1000:
        return None
    return int(value)

def _group_find_member(group, target, pending=False):
    if not isinstance(target,str):
        return None
    names=set(group["members"])
    if pending:
        names.update(group.get("pending",set()))
    target=target.strip().casefold()
    return next((name for name in names if name.casefold()==target),None)

def _group_remove(group, member):
    group["members"].discard(member)
    group.setdefault("pending",set()).discard(member)
    group["member_roles"].pop(member,None)
    group["timeouts"].pop(member,None)
    for channel in group["channels"].values():
        channel["memberNames"]=[name for name in channel["memberNames"] if name!=member]
    send_to_user(member,{"type":"group_removed","groupId":group["id"]})

def _group_automod_allow(handler,group,message,channel_id):
    settings=_group_init(group)["automod"]
    normalized=_q7(message)
    for word in settings["words"]:
        term=_q7(word)
        compact=re.sub(r"(.)\1+",r"\1",normalized)
        if term and (term in normalized or len(term)>=4 and re.sub(r"(.)\1+",r"\1",term) in compact or _q10(message,[term])):
            handler.send_error_msg("Message blocked by this group's AutoMod",code="group_automod_blocked")
            _group_audit(group,"automod_block",handler.username,handler.username,channel_id)
            schedule_state_save()
            return False
    if settings["spamEnabled"] and not _rate_allow(handler,"group_spam:"+group["id"],settings["spamLimit"],5.0):
        _group_audit(group,"automod_spam",handler.username,handler.username,channel_id)
        schedule_state_save()
        return False
    return True

def _group_restore_settings(group,item):
    _group_init(group)
    group["description"]=sanitize_text(item.get("description") or "",180).strip()
    group["banner"]=item.get("banner") if isinstance(item.get("banner"),str) and item.get("banner") in GROUP_BANNERS else "none"
    group["bannerColor"]=normalize_chat_color(item.get("bannerColor"),"263448")
    raw_roles=item.get("roles")
    if isinstance(raw_roles,dict):
        for role_id,role in list(raw_roles.items())[:GROUP_MAX_ROLES]:
            if not isinstance(role,dict) or not isinstance(role_id,str) or not role_id or len(role_id)>64: continue
            if role_id=="everyone":
                group["roles"]["everyone"]["permissions"]=_group_permission_map(role.get("permissions"))
                continue
            position=_group_valid_position(role.get("position"))
            name=sanitize_text(role.get("name") or "",CONFIG["max_group_name_length"]).strip()
            if position and name:
                group["roles"][role_id]={"id":role_id,"name":name,"color":normalize_chat_color(role.get("color")),"position":position,"permissions":_group_permission_map(role.get("permissions")),"fixed":False}
    raw_assignments=item.get("member_roles")
    if isinstance(raw_assignments,dict):
        for name,ids in raw_assignments.items():
            if name in group["members"] and name!=group["owner"] and isinstance(ids,list):
                group["member_roles"][name]=list(dict.fromkeys(rid for rid in ids[:GROUP_MAX_ROLES] if isinstance(rid,str) and rid!="everyone" and rid in group["roles"]))
    raw_channels=item.get("channels")
    if isinstance(raw_channels,dict):
        for cid,channel in list(raw_channels.items())[:GROUP_MAX_CHANNELS]:
            if not isinstance(cid,str) or not cid or cid=="general" or len(cid)>64 or not isinstance(channel,dict):continue
            name=sanitize_text(channel.get("name") or "",50).strip()
            if not name:continue
            messages=deque(maxlen=100)
            for index,record in enumerate((channel.get("messages") or [])[-100:]):
                if not isinstance(record,dict) or record.get("deleted"):continue
                message=sanitize_text(record.get("message") or "",CONFIG["max_message_length"])
                if message:
                    row=dict(record,message=message)
                    row["messageId"]=sanitize_text(row.get("messageId") or "",64).strip() or hashlib.sha256(f"{group['id']}:{cid}:{index}:{row.get('timestamp')}:{row.get('from')}".encode()).hexdigest()[:20]
                    row.setdefault("reply",None);row.setdefault("edited",False);row.setdefault("editedAt",None)
                    messages.append(row)
            role_ids=channel.get("roleIds") if isinstance(channel.get("roleIds"),list) else []
            member_names=channel.get("memberNames") if isinstance(channel.get("memberNames"),list) else []
            group["channels"][cid]={"id":cid,"name":name,"category":sanitize_text(channel.get("category") or "",32).strip(),"private":channel.get("private") is True,"roleIds":list(dict.fromkeys(rid for rid in role_ids if isinstance(rid,str) and rid!="everyone" and rid in group["roles"])),"memberNames":list(dict.fromkeys(n for n in member_names if isinstance(n,str) and n in group["members"])),"messages":messages}
    raw_auto=item.get("automod")
    if isinstance(raw_auto,dict):
        words=raw_auto.get("words")
        if isinstance(words,list):
            group["automod"]["words"]=[sanitize_text(w,32).strip() for w in words[:GROUP_MAX_AUTOMOD_WORDS] if isinstance(w,str) and _q7(w)]
        group["automod"]["spamEnabled"]=raw_auto.get("spamEnabled") is True
        limit=raw_auto.get("spamLimit")
        if isinstance(limit,int) and not isinstance(limit,bool) and 3<=limit<=20:
            group["automod"]["spamLimit"]=limit
    for key in ("bans","timeouts"):
        rows=item.get(key)
        if isinstance(rows,dict):
            for name,row in list(rows.items())[:200]:
                if not isinstance(name,str) or not isinstance(row,dict) or name==group["owner"]:continue
                if key=="timeouts" and (name not in group["members"] or not isinstance(row.get("until"),(int,float)) or not math.isfinite(row["until"]) or row["until"]<=time.time()):continue
                group[key][name]=dict(row)
    raw_audit=item.get("audit")
    if isinstance(raw_audit,list):
        for row in raw_audit[-GROUP_MAX_AUDIT:]:
            if isinstance(row,dict):
                group["audit"].append({key:row[key] for key in ("action","actor","target","timestamp","channelId") if key in row})
    used={}
    for cid,ch in group["channels"].items():
        key=ch.get("category","").casefold()
        taken=used.setdefault(key,set())
        pos=item.get("channels",{}).get(cid,{}).get("position")
        if not isinstance(pos,int) or isinstance(pos,bool) or not 1<=pos<=1000 or pos in taken:
            pos=next(i for i in range(1,1001) if i not in taken)
        taken.add(pos);ch["position"]=pos
    codes=item.get("invite_codes",{})
    group["invite_codes"]={code:row for code,row in codes.items() if isinstance(row,dict) and row.get("expiresAt",0)>time.time()} if isinstance(codes,dict) else {}

def _group_state_settings(group):
    _group_init(group)
    return {"description":group["description"],"banner":group["banner"],"bannerColor":group["bannerColor"],
        "roles":group["roles"],"member_roles":group["member_roles"],
        "channels":{cid:dict(channel,messages=list(channel["messages"])) for cid,channel in group["channels"].items()},
        "automod":group["automod"],"audit":list(group["audit"]),"bans":group["bans"],"invite_codes":group.get("invite_codes",{}),
        "timeouts":{name:item for name in list(group["timeouts"]) if (item:=_group_timeout(group,name))}}

def chat_history_snapshot(viewer=None):
    history = []
    for message_id in chat_message_order:
        record = chat_messages.get(message_id)
        if record and not record.get("deleted"):
            history.append(_chat_payload(record, "chat", viewer))
    return history

def _serialize_state():
    groups = []
    for group in group_chats.values():
        groups.append({
            "id": group["id"],
            "name": group["name"],
            "owner": group["owner"],
            "icon": _group_icon(group.get("icon")) or "users",
            "color": normalize_chat_color(group.get("color")),
            "members": sorted(group["members"], key=str.lower),
            "pending": sorted(group.get("pending", set()), key=str.lower),
            "created_at": group["created_at"],
            "messages": list(group["messages"]),
            **_group_state_settings(group),
        })

    history = []
    for message_id in chat_message_order:
        record = chat_messages.get(message_id)
        if record and not record.get("deleted"):
            history.append(record)

    profiles = []
    for profile in admin_profiles.values():
        if not isinstance(profile, dict):
            continue
        username = sanitize_text(profile.get("username") or "", CONFIG["max_username_length"]).strip()
        user_id = coerce_user_id(profile.get("user_id"))
        if not username and not user_id:
            continue
        profiles.append({
            "username": username,
            "user_id": user_id,
            "appearance_username": sanitize_text(profile.get("appearance_username") or "", CONFIG["max_username_length"]).strip() or None,
            "appearance_display_name": sanitize_text(profile.get("appearance_display_name") or "", CONFIG["max_username_length"]).strip() or None,
            "appearance_user_id": coerce_user_id(profile.get("appearance_user_id")),
            "show_admin_tag": profile.get("show_admin_tag", True) is not False,
            "rainbow_messages": profile.get("rainbow_messages", True) is not False,
        })

    known = []
    for entry in known_hwids.values():
        if isinstance(entry, dict):
            username = sanitize_text(entry.get("username") or "", CONFIG["max_username_length"]).strip()
            digest = entry.get("hwid")
            user_id = coerce_user_id(entry.get("user_id"))
        else:
            username = ""
            digest = entry
            user_id = None
        if username and isinstance(digest, str) and len(digest) == 64:
            known.append({"username": username, "hwid": digest, "user_id": user_id})

    return {
        "version": 6,
        "chat_accounts": chat_accounts,
        "groups": groups,
        "admin_profiles": profiles,
        "chat_messages": history,
        "banned_users": get_ban_list(),
        "muted": get_mute_list(),
        "banned_hwids": sorted(banned_hwids),
        "known_hwids": known,
    }

def _save_state_now():
    if not STATE_FILE:
        return
    try:
        parent = os.path.dirname(STATE_FILE)
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = STATE_FILE + ".tmp"
        with open(tmp_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(_serialize_state(), f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp_path, STATE_FILE)
    except Exception as exc:
        print("state save failed:", exc)

def schedule_state_save():
    global STATE_SAVE_HANDLE
    if STATE_SAVE_HANDLE is not None:
        return

    def flush():
        global STATE_SAVE_HANDLE
        STATE_SAVE_HANDLE = None
        _save_state_now()

    try:
        STATE_SAVE_HANDLE = tornado.ioloop.IOLoop.current().call_later(0.15, flush)
    except Exception:
        STATE_SAVE_HANDLE = None
        _save_state_now()

def _load_state():
    if not STATE_FILE or not os.path.isfile(STATE_FILE):
        return
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            payload = json.load(f)
    except Exception as exc:
        print("state load failed:", exc)
        return

    loaded_accounts=payload.get("chat_accounts",{}) if isinstance(payload,dict) else {}
    if isinstance(loaded_accounts,dict):
        for uid,row in list(loaded_accounts.items())[:20000]:
            if isinstance(uid,str) and uid.isdigit() and isinstance(row,dict):
                blocked=row.get("blocked",{});favorites=row.get("favorites",{})
                chat_accounts[uid]={"blocked":{k:v for k,v in list(blocked.items())[:200] if isinstance(k,str) and k.isdigit() and isinstance(v,str)} if isinstance(blocked,dict) else {},
                    "favorites":{k:[x for x in v[:24] if isinstance(x,str)] for k,v in list(favorites.items())[:20] if isinstance(k,str) and isinstance(v,list)} if isinstance(favorites,dict) else {},
                    "status":_profile_text(row.get("status",""),80) or "","bio":_profile_text(row.get("bio",""),240) or "",
                    "dm_peers":{k:v for k,v in list(row.get("dm_peers",{}).items())[:100] if isinstance(k,str) and k.isdigit() and isinstance(v,str)} if isinstance(row.get("dm_peers"),dict) else {}}
    loaded_banned = payload.get("banned_users") if isinstance(payload, dict) else None
    if isinstance(loaded_banned, list):
        for item in loaded_banned:
            username = sanitize_text(item or "", CONFIG["max_username_length"]).strip().lower()
            if username:
                banned_users.add(username)

    loaded_muted = payload.get("muted") if isinstance(payload, dict) else None
    if isinstance(loaded_muted, list):
        now = time.time()
        for item in loaded_muted:
            if not isinstance(item, dict):
                continue
            username = sanitize_text(item.get("username") or "", CONFIG["max_username_length"]).strip().lower()
            try:
                until = float(item.get("until"))
            except Exception:
                continue
            if username and until > now:
                muted_until[username] = {
                    "until": until,
                    "reason": sanitize_text(item.get("reason") or "", 200),
                }

    loaded_hwid_bans = payload.get("banned_hwids") if isinstance(payload, dict) else None
    if isinstance(loaded_hwid_bans, list):
        for item in loaded_hwid_bans:
            digest = sanitize_text(item or "", 64).strip().lower()
            if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
                banned_hwids.add(digest)

    loaded_profiles = payload.get("admin_profiles") if isinstance(payload, dict) else None
    if isinstance(loaded_profiles, list):
        for item in loaded_profiles:
            if not isinstance(item, dict):
                continue
            username = sanitize_text(item.get("username") or "", CONFIG["max_username_length"]).strip()
            user_id = coerce_user_id(item.get("user_id"))
            key = _admin_profile_key(username, user_id)
            if not key:
                continue
            appearance_username = sanitize_text(
                item.get("appearance_username") or "",
                CONFIG["max_username_length"],
            ).strip()
            admin_profiles[key] = {
                "username": username,
                "user_id": user_id,
                "appearance_username": appearance_username or None,
                "appearance_display_name": sanitize_text(
                    item.get("appearance_display_name") or "",
                    CONFIG["max_username_length"],
                ).strip() if appearance_username else None,
                "appearance_user_id": coerce_user_id(item.get("appearance_user_id")) if appearance_username else None,
                "show_admin_tag": item.get("show_admin_tag", True) is not False,
                "rainbow_messages": item.get("rainbow_messages", True) is not False,
            }

    loaded_known_hwids = payload.get("known_hwids") if isinstance(payload, dict) else None
    if isinstance(loaded_known_hwids, list):
        for item in loaded_known_hwids:
            if not isinstance(item, dict):
                continue
            username = sanitize_text(item.get("username") or "", CONFIG["max_username_length"]).strip()
            digest = sanitize_text(item.get("hwid") or "", 64).strip().lower()
            user_id = coerce_user_id(item.get("user_id"))
            if username and len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest):
                known_hwids[username.lower()] = {"username": username, "hwid": digest, "user_id": user_id}

    loaded_groups = payload.get("groups") if isinstance(payload, dict) else None
    if isinstance(loaded_groups, list):
        for item in loaded_groups:
            if not isinstance(item, dict):
                continue
            group_id = sanitize_text(item.get("id") or "", 64).strip()
            name = sanitize_text(item.get("name") or "", CONFIG["max_group_name_length"]).strip()
            owner = sanitize_text(item.get("owner") or "", CONFIG["max_username_length"]).strip()
            if not group_id or not name or not owner:
                continue
            members = {
                sanitize_text(member, CONFIG["max_username_length"]).strip()
                for member in (item.get("members") or [])
                if sanitize_text(member, CONFIG["max_username_length"]).strip()
            }
            members.add(owner)
            pending = {
                sanitize_text(member, CONFIG["max_username_length"]).strip()
                for member in (item.get("pending") or [])
                if sanitize_text(member, CONFIG["max_username_length"]).strip()
            }
            pending.difference_update(members)
            messages = deque(maxlen=100)
            for index, message in enumerate(item.get("messages") or []):
                if isinstance(message, dict):
                    text = sanitize_text(message.get("message") or "", CONFIG["max_message_length"])
                    if text and not message.get("deleted"):
                        restored = dict(message)
                        restored["message"] = text
                        restored["messageId"] = sanitize_text(restored.get("messageId") or "", 64).strip() or hashlib.sha256(f"{group_id}:{index}:{restored.get('timestamp')}:{restored.get('from')}".encode()).hexdigest()[:20]
                        restored["edited"] = bool(restored.get("edited"))
                        restored.setdefault("editedAt", None)
                        restored.setdefault("reply", None)
                        messages.append(restored)
            try:
                created_at = float(item.get("created_at") or time.time())
            except Exception:
                created_at = time.time()
            group_chats[group_id] = {
                "id": group_id,
                "name": name,
                "owner": owner,
                "icon": _group_icon(item.get("icon")) or "users",
                "color": normalize_chat_color(item.get("color")),
                "members": members,
                "pending": pending,
                "created_at": created_at,
                "messages": messages,
            }
            _group_restore_settings(group_chats[group_id],item)

    loaded_history = payload.get("chat_messages") if isinstance(payload, dict) else None
    if isinstance(loaded_history, list):
        for item in loaded_history:
            if not isinstance(item, dict):
                continue
            message_id = sanitize_text(item.get("message_id") or "", 64).strip()
            message = sanitize_text(item.get("message") or "", CONFIG["max_message_length"])
            username = sanitize_text(item.get("username") or "", CONFIG["max_username_length"]).strip()
            if not message_id or not message or not username:
                continue
            record = dict(item)
            record["message_id"] = message_id
            record["message"] = message
            record["username"] = username
            record["deleted"] = False
            chat_messages[message_id] = record
            chat_message_order.append(message_id)
        _trim_chat_history()

_load_state()

def push_presence():
    users = get_user_list()
    admins = get_user_list_admin()

    for name, ws in list(connections.items()):
        info = user_data.get(name) or {}
        if info.get("connection") is not ws or info.get("hidden"):
            continue

        ws.send_presence("user_list", users)
        if info.get("admin"):
            ws.send_presence("user_list_admin", admins)


def _flush_presence():
    global PRESENCE_UPDATE_HANDLE
    PRESENCE_UPDATE_HANDLE = None
    push_presence()


def schedule_presence():
    global PRESENCE_UPDATE_HANDLE
    if PRESENCE_UPDATE_HANDLE is not None:
        return
    PRESENCE_UPDATE_HANDLE = tornado.ioloop.IOLoop.current().call_later(
        roaming.presence_delay(),
        _flush_presence,
    )

class IntegrationHandler(tornado.websocket.WebSocketHandler):
    def get_compression_options(self):
        return {}

    def send_presence(self, kind, users):
        encoded = json.dumps(users, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        digest = hashlib.sha256(encoded.encode()).digest()
        prior = getattr(self, "_presence_digests", {})
        if roaming.limited() and prior.get(kind) == digest:
            return
        prior[kind] = digest
        self._presence_digests = prior
        self.send({"type": kind, "users": users})

    def check_origin(self, origin):
        return True

    async def get(self):
        if self.request.headers.get("Upgrade", "").lower() != "websocket":
            self.set_status(426)
            self.set_header("Content-Type", "text/plain")
            self.finish("WebSocket upgrade required; use the HTTP fallback endpoints.")
            return
        await super().get()

    def open(self):
        self.username = None
        self.ip = self.request.remote_ip
        print("new connection from", self.ip)

    async def on_message(self, message):
        try:
            data = json.loads(message)
        except Exception:
            self.send_error_msg("Invalid JSON")
            return

        await dispatch_message(self, data)

    async def _dispatch_message(self, data):
        await dispatch_message(self, data)

    def _close_client(self):
        self.on_close()

    def on_close(self):
        if self.username:
            print(self.username, "disconnected")
            self.remove_user()

    def send(self, obj):
        t = obj.get("type") if isinstance(obj, dict) else None
        if t in ("user_list", "user_list_admin"):
            users = obj.get("users") or []
            encoded = json.dumps(users, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
            prior = getattr(self, "_presence_digests", {})
            prior[t] = hashlib.sha256(encoded.encode()).digest()
            self._presence_digests = prior
            try:
                total = len(users)
            except Exception:
                total = 0
            max_chunk = 50
            if total > max_chunk:
                chunks = (total + max_chunk - 1) // max_chunk
                snapshot_id = uuid.uuid4().hex
                snapshot_time = time.time()
                for i in range(0, total, max_chunk):
                    chunk = dict(obj)
                    chunk_users = users[i : i + max_chunk]
                    chunk["users"] = chunk_users
                    chunk["chunkIndex"] = i // max_chunk
                    chunk["chunkTotal"] = chunks
                    chunk["snapshotId"] = snapshot_id
                    chunk["timestamp"] = snapshot_time
                    try:
                        self.write_message(json.dumps(chunk, ensure_ascii=False, separators=(",", ":")) + "\n")
                    except Exception:
                        pass
                return
        payload = dict(obj)
        payload.setdefault("timestamp", time.time())
        try:
            self.write_message(json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n")
        except Exception:
            pass

    def send_error_msg(self, msg, code=None, **extra):
        payload = {"type": "error", "message": msg}
        if code:
            payload["code"] = code
        payload.update(extra or {})
        self.send(payload)

    def add_user(self, username, hidden, user_id=None, is_admin=False, game_status=None, experience_name="", subplace_name="", universe_id=None, root_place_id=None, place_id=None, job_id=None, executor_name="", executor_version="", device_type="", activity_hidden=False, display_name="", chat_color="78AAFF", chat_color2=None, hwid_hash=None):
        saved_profile = get_admin_profile(username, user_id) if is_admin else None
        appearance_username = None
        appearance_display_name = None
        appearance_user_id = None
        show_admin_tag = True
        rainbow_messages = True

        if isinstance(saved_profile, dict):
            show_admin_tag = saved_profile.get("show_admin_tag", True) is not False
            rainbow_messages = saved_profile.get("rainbow_messages", True) is not False
            saved_appearance = sanitize_text(
                saved_profile.get("appearance_username") or "",
                CONFIG["max_username_length"],
            ).strip()
            saved_appearance_user_id = coerce_user_id(saved_profile.get("appearance_user_id"))
            if saved_appearance and saved_appearance_user_id:
                online_target = find_online_username(saved_appearance)
                if not online_target or online_target == username:
                    appearance_username = saved_appearance
                    appearance_display_name = sanitize_text(
                        saved_profile.get("appearance_display_name") or "",
                        CONFIG["max_username_length"],
                    ).strip()
                    appearance_user_id = saved_appearance_user_id

        connections[username] = self
        user_data[username] = {
            "connection": self,
            "session_id": uuid.uuid4().hex,
            "username": username,
            "hidden": hidden,
            "last_seen": time.time(),
            "transport": "http" if hasattr(self, "client_id") else "websocket",
            "user_id": user_id,
            "admin": bool(is_admin),
            "game_status": game_status or "",
            "experience_name": experience_name or "",
            "subplace_name": subplace_name or "",
            "universe_id": universe_id,
            "root_place_id": root_place_id,
            "place_id": place_id,
            "job_id": job_id,
            "executor": "",
            "executor_reported": False,
            "executor_version": "",
            "device": device_type or "",
            "activity_hidden": bool(activity_hidden),
            "display_name": display_name or "",
            "appearance_username": appearance_username,
            "appearance_display_name": appearance_display_name,
            "appearance_user_id": appearance_user_id,
            "_saved_appearance_username": saved_profile.get("appearance_username") if isinstance(saved_profile, dict) else None,
            "_saved_appearance_display_name": saved_profile.get("appearance_display_name") if isinstance(saved_profile, dict) else None,
            "_saved_appearance_user_id": coerce_user_id(saved_profile.get("appearance_user_id")) if isinstance(saved_profile, dict) else None,
            "show_admin_tag": show_admin_tag,
            "rainbow_messages": rainbow_messages,
            "chat_color": normalize_chat_color(chat_color),
            "chat_color2": normalize_optional_chat_color(chat_color2),
            "hwid": hwid_hash,
        }

    def remove_user(self):
        u = self.username
        if not u:
            return
        if connections.get(u) is not self:
            self.username = None
            return
        connections.pop(u, None)
        info = user_data.get(u)
        if info and info.get("connection") is self:
            user_data.pop(u, None)
        self.username = None
        schedule_presence()

    async def handle_register(self, data):
        if data.get("is_server") is not True:
            self.send_error_msg("Client outdated / not allowed", code="client_blocked")
            try:
                self.close(4004, "Client blocked")
            except Exception:
                pass
            return

        hidden = bool(data.get("hidden", False))
        user_id = coerce_user_id(data.get("userId"))
        character_appearance = data.get("characterAppearance")
        activity_hidden = bool(data.get("activityHidden", False) or data.get("activity_hidden", False))
        raw_game = (data.get("game") or "").strip()
        experience_name = sanitize_text(data.get("experienceName") or "", CONFIG["max_game_name_length"]).strip()
        subplace_name = sanitize_text(data.get("subplaceName") or "", CONFIG["max_game_name_length"]).strip()
        universe_id = coerce_user_id(data.get("universeId"))
        root_place_id = coerce_user_id(data.get("rootPlaceId"))
        place_id = coerce_user_id(data.get("placeId"))
        job_id = sanitize_text(data.get("jobId") or "", 128).strip()
        executor_name = ""
        executor_version = ""
        device_type = sanitize_text(data.get("device") or "", CONFIG["max_device_name_length"]).strip().lower()
        if device_type not in ("mobile", "desktop", "console", "unknown"):
            device_type = "unknown"
        chat_color = normalize_chat_color(data.get("chatColor"))
        chat_color2 = normalize_optional_chat_color(data.get("chatColor2"))
        if chat_color2 == chat_color:
            chat_color2 = None
        hwid_hash = None

        if len(raw_game) > CONFIG["max_game_name_length"]:
            raw_game = raw_game[: CONFIG["max_game_name_length"]]
        raw_game = sanitize_text(raw_game, CONFIG["max_game_name_length"])

        if not user_id or user_id <= 0:
            self.send_error_msg("Missing/invalid userId")
            return

        if universe_id and (not experience_name or not root_place_id):
            try:
                verified_game_name, verified_root_place_id = await asyncio.wait_for(
                    fetch_roblox_game(universe_id),
                    timeout=2.5,
                )
            except Exception:
                verified_game_name, verified_root_place_id = None, None
            if verified_game_name:
                experience_name = verified_game_name
            if verified_root_place_id:
                root_place_id = verified_root_place_id

        if experience_name:
            current_place_name = subplace_name
            if not current_place_name and raw_game and raw_game != experience_name:
                if " | " in raw_game:
                    current_place_name = raw_game.split(" | ", 1)[1].strip()
                else:
                    current_place_name = raw_game
            if place_id and root_place_id and place_id != root_place_id and current_place_name and current_place_name != experience_name:
                raw_game = f"{experience_name} | {current_place_name}"
                subplace_name = current_place_name
            else:
                raw_game = experience_name
                subplace_name = ""
            raw_game = sanitize_text(raw_game, CONFIG["max_game_name_length"])

        rb_name, rb_display = await fetch_roblox_user(user_id)
        if not rb_name:
            self.send_error_msg("Could not verify Roblox user")
            return

        username = rb_name
        display_name = rb_display or ""

        identity_ok, identity_detail = await verify_registration_identity(
            user_id,
            hwid_hash,
            character_appearance,
        )
        if not identity_ok:
            self.send_error_msg(identity_detail, code="identity_verification_failed")
            try:
                self.close(4003, "Roblox identity verification failed")
            except Exception:
                pass
            return

        if len(username) > CONFIG["max_username_length"]:
            username = username[: CONFIG["max_username_length"]]

        if is_banned(username):
            self.send_error_msg("You are banned from NA Chat")
            try:
                self.close(4003, "Banned from NA Chat")
            except Exception:
                pass
            return

        prior=known_hwids.get(username.lower())
        if isinstance(prior,dict) and prior.get("user_id")==user_id and is_hwid_banned(prior.get("hwid")):
            self.send_error_msg("This account has an existing ban",code="hwid_banned")
            self.close(4003,"Banned from NA Chat")
            return

        if username in connections and connections[username] is not self:
            existing = user_data.get(username, {})
            if existing.get("user_id") != user_id:
                self.send_error_msg("That username is already online")
                return
            try:
                connections[username].close(1000, "Replaced")
            except Exception:
                pass

        is_admin = user_id in ADMIN_IDS

        self.username = username
        self.add_user(
            username,
            hidden,
            user_id=user_id,
            is_admin=is_admin,
            game_status=raw_game,
            experience_name=experience_name,
            subplace_name=subplace_name,
            universe_id=universe_id,
            root_place_id=root_place_id,
            place_id=place_id,
            job_id=job_id,
            executor_name=executor_name,
            executor_version=executor_version,
            device_type=device_type,
            activity_hidden=activity_hidden,
            display_name=display_name,
            chat_color=chat_color,
            chat_color2=chat_color2,
            hwid_hash=hwid_hash,
        )
        user_data[username]["group_features_v5"]=data.get("groupFeaturesV5") is True
        schedule_presence()

        self.send(
            {
                "type": "registered",
                "username": username,
                "displayName": display_name,
                "chatColor": chat_color,
                "chatColor2": chat_color2,
                "token": "dummy_token",
                "hidden": hidden,
                "userId": user_id,
                "admin": is_admin,
                "game": raw_game,
                "experienceName": experience_name,
                "subplaceName": subplace_name,
                "universeId": universe_id,
                "rootPlaceId": root_place_id,
                "placeId": place_id,
                "jobId": job_id,
                "executor": "",
                "executorReported": False,
                "executorVersion": "",
                "device": device_type,
                "activityHidden": activity_hidden,
            }
        )

        _send_block_list(self)
        self.send({"type":"profile_updated","profile":_profile(username)})
        self.send({"type": "chat_history", "messages": chat_history_snapshot(username)})
        self.send({"type": "user_list", "users": get_user_list()})
        if is_admin:
            info = user_data.get(username, {})
            presentation = get_admin_presentation(info)
            self.send({
                "type": "admin_presentation_updated",
                "showTag": bool(info.get("show_admin_tag", True)),
                "rainbowMessages": bool(info.get("rainbow_messages", True)),
                "effectiveShowTag": presentation["show_tag"],
                "effectiveRainbowMessages": presentation["rainbow"],
            })
            if info.get("appearance_username") and info.get("appearance_user_id"):
                self.send({
                    "type": "admin_disguise_updated",
                    "enabled": True,
                    "username": info.get("appearance_username"),
                    "displayName": info.get("appearance_display_name") or "",
                    "userId": info.get("appearance_user_id"),
                })
            else:
                self.send({"type": "admin_disguise_updated", "enabled": False})
            self.send({"type": "user_list_admin", "users": get_user_list_admin()})
            self.send(get_admin_state())
            self.send({"type": "admin_dm_history", "messages": list(admin_dm_history)})
        self.send({"type": "group_list", "groups": groups_for_user(username)})
        for group in pending_groups_for_user(username):
            self.send({"type": "group_invite", "group": group})

    def handle_chat(self, data):
        if not _can_chat_write(self):
            return
        if not _rate_allow(self, "message", 12, 10.0):
            return
        info = user_data[self.username]
        msg = _validated_message(self, data.get("message"))
        if msg is None:
            return

        reply = None
        reply_id = sanitize_text(data.get("replyTo") or "", 64).strip()
        if reply_id:
            reply = _chat_reply_snapshot(chat_messages.get(reply_id))
            if not reply:
                self.send_error_msg("Reply target is no longer available", code="reply_target_missing")
                return

        now = time.time()
        message_id = uuid.uuid4().hex[:20]
        presented_username, presented_display_name, presented_user_id = get_presented_identity(self.username, info)
        presentation = get_admin_presentation(info)
        record = {
            "message_id": message_id,
            "username": presented_username,
            "display_name": presented_display_name,
            "author_username": self.username,
            "author_user_id": info.get("user_id"),
            "message": msg,
            "timestamp": now,
            "user_id": presented_user_id,
            "admin": bool(info.get("admin", False)),
            "disguised": presentation["disguised"],
            "show_admin_tag": presentation["show_tag"],
            "rainbow_messages": presentation["rainbow"],
            "game": info.get("game_status") or "",
            "chat_color": normalize_chat_color(info.get("chat_color")),
            "chat_color2": normalize_optional_chat_color(info.get("chat_color2")),
            "reply": reply,
            "edited": False,
            "edited_at": None,
            "deleted": False,
        }
        chat_messages[message_id] = record
        chat_message_order.append(message_id)
        _trim_chat_history()
        broadcast(_chat_payload(record, "chat"))
        _mention_notifications(self.username,record['message'],message_id)
        schedule_state_save()

    def handle_edit_message(self, data):
        if not _can_chat_write(self) or not _rate_allow(self, "mutation", 12, 10.0):
            return
        info = user_data[self.username]
        message_id = sanitize_text(data.get("messageId") or "", 64).strip()
        group_id = sanitize_text(data.get("groupId") or "", 64).strip()
        if group_id:
            group, _ = _group_actor(self,data,write=True)
            if not group:
                return
            channel_id=sanitize_text(data.get("channelId") or "general",64)
            if not _group_can_send(group,self.username,channel_id) or channel_id!="general" and not _group_features_v5(self.username):
                self.send_error_msg("Room not available",code="group_channel_denied")
                return
            channel=_group_channel(group,channel_id)
            record = _group_record(group, message_id,channel_id)
            if not record:
                self.send_error_msg("Message not found", code="message_not_found")
                return
            if not _group_owned_by(record, info):
                self.send_error_msg("You are not allowed to edit this message", code="message_not_owned")
                return
            message = _validated_message(self, data.get("message"))
            if message is None:
                return
            if message == record.get("message"):
                return
            if not _group_automod_allow(self,group,message,channel_id):
                return
            record["message"] = message
            record["edited"] = True
            record["editedAt"] = time.time()
            for item in channel["messages"]:
                if isinstance(item.get("reply"), dict) and item["reply"].get("messageId") == message_id:
                    item["reply"] = _group_reply_snapshot(record)
            _group_emit(group, _group_edit_payload(group, record,channel_id),channel_id)
            push_group_update(group)
            schedule_state_save()
            return
        record = chat_messages.get(message_id)
        if not record or record.get("deleted"):
            self.send_error_msg("Message not found", code="message_not_found")
            return
        if not _chat_record_owned_by(record, info):
            self.send_error_msg("You are not allowed to edit this message", code="message_not_owned")
            return
        message = _validated_message(self, data.get("message"))
        if message is None:
            return
        if message == record.get("message"):
            return
        record["message"] = message
        record["edited"] = True
        record["edited_at"] = time.time()
        broadcast(_chat_payload(record, "message_edited"))
        schedule_state_save()

    def handle_delete_message(self, data):
        info = _current_chat_session(self)
        if not info:
            self.send_error_msg("Not registered")
            return
        if not _rate_allow(self, "mutation", 12, 10.0):
            return
        message_id = sanitize_text(data.get("messageId") or "", 64).strip()
        group_id = sanitize_text(data.get("groupId") or "", 64).strip()
        if group_id:
            group,_=_group_actor(self,data)
            if not group:
                return
            channel_id=sanitize_text(data.get("channelId") or "general",64)
            if not _group_can_view(group,self.username,channel_id) or channel_id!="general" and not _group_features_v5(self.username):
                self.send_error_msg("Room not available",code="group_channel_denied")
                return
            channel=_group_channel(group,channel_id)
            record = _group_record(group,message_id,channel_id)
            if not record:
                self.send_error_msg("Message not found",code="message_not_found")
                return
            own=_group_owned_by(record,info)
            author=record.get("authorUsername",record.get("from"))
            if not own and not (_group_permissions(group,self.username)["moderate_messages"] and _group_target_control(group,self.username,author) and not _group_timeout(group,self.username)):
                self.send_error_msg("You are not allowed to delete this message",code="message_not_owned")
                return
            channel["messages"].remove(record)
            if not own:
                _group_audit(group,"message_delete",self.username,message_id,channel_id)
            for item in channel["messages"]:
                if isinstance(item.get("reply"), dict) and item["reply"].get("messageId") == message_id:
                    item["reply"] = None
            _group_emit(group, {
                "type": "group_message_deleted" if channel_id=="general" else "group_channel_message_deleted",
                "groupId": group_id,
                "channelId": channel_id,
                "messageId": message_id,
                "username": record.get("from"),
                "userId": record.get("userId"),
                "timestamp": time.time(),
            },channel_id)
            push_group_update(group)
            schedule_state_save()
            return
        record = chat_messages.get(message_id)
        if not record or record.get("deleted"):
            self.send_error_msg("Message not found", code="message_not_found")
            return
        if not _chat_record_can_modify(record, info):
            self.send_error_msg("You are not allowed to delete this message", code="message_not_owned")
            return
        record["deleted"] = True
        record["deleted_at"] = time.time()
        broadcast({
            "type": "message_deleted",
            "messageId": message_id,
            "username": record.get("username"),
            "displayName": record.get("display_name") or "",
            "userId": record.get("user_id"),
            "timestamp": record.get("deleted_at"),
        })
        schedule_state_save()

    def handle_heartbeat(self):
        if not self.username:
            return
        d = user_data.get(self.username)
        if d and connections.get(self.username) is self and d.get("connection") is self:
            d["last_seen"] = time.time()
        self.send({"type": "heartbeat_ack"})

    def handle_get_users(self):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        if user_data.get(self.username, {}).get("hidden"):
            self.send_error_msg("Hidden users cannot view user list")
            return
        self.send({"type": "user_list", "users": get_user_list()})

    def handle_get_users_admin(self):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized")
            return
        if info.get("hidden"):
            self.send_error_msg("Hidden users cannot view user list")
            return
        self.send({"type": "user_list_admin", "users": get_user_list_admin()})

    def handle_set_hidden(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        new_hidden = bool(data.get("hidden", False))
        old_hidden = user_data.get(self.username, {}).get("hidden", False)
        if new_hidden == old_hidden:
            return
        user_data[self.username]["hidden"] = new_hidden
        schedule_presence()
        self.send({"type": "hidden_updated", "hidden": new_hidden})

    def handle_set_activity_hidden(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        new_hidden = bool(data.get("activityHidden", data.get("activity_hidden", False)))
        info = user_data.get(self.username)
        if not info:
            self.send_error_msg("Not registered")
            return
        info["activity_hidden"] = new_hidden
        schedule_presence()
        self.send({"type": "activity_updated", "activityHidden": new_hidden})

    def handle_set_chat_color(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username)
        if not info or info.get("connection") is not self:
            self.send_error_msg("Not registered")
            return
        color = normalize_chat_color(data.get("chatColor"))
        color2 = normalize_optional_chat_color(data.get("chatColor2"))
        if color2 == color:
            color2 = None
        info["chat_color"] = color
        info["chat_color2"] = color2
        self.send({"type": "chat_color_updated", "chatColor": color, "chatColor2": color2})

    def handle_typing(self, data):
        info = _current_chat_session(self)
        if not info or info.get("hidden") or is_banned(self.username) or get_mute_info(self.username):
            return
        is_typing = data.get("is_typing") is True
        scope = sanitize_text(data.get("scope") or "global", 64)
        if scope == "global":
            recipients = None
        elif scope.startswith("group:"):
            group_id, _, channel_id=scope[6:].partition(":")
            channel_id=channel_id or "general"
            group=group_chats.get(group_id)
            if not group or not _group_can_send(group,self.username,channel_id) or channel_id!="general" and not _group_features_v5(self.username):
                return
            recipients=[name for name in group["members"] if _group_can_view(group,name,channel_id) and (channel_id=="general" or _group_features_v5(name))]
        elif scope.startswith("dm:"):
            target = find_online_username(scope[3:])
            if not target or target == self.username or _mutually_blocked(self.username,target):
                return
            recipients = (target,)
        else:
            return
        now = time.monotonic()
        states = info.setdefault("typing_states", {})
        previous_state, previous_time = states.get(scope, (None, 0.0))
        if now - previous_time < 0.5 and previous_state == is_typing:
            return
        if not _rate_allow(self, "typing", 12, 10.0):
            return
        if len(states) >= 50 and scope not in states:
            states.pop(next(iter(states)), None)
        states[scope] = (is_typing, now)
        payload = {"type": "typing", "username": self.username, "is_typing": is_typing, "scope": scope}
        if recipients is None:
            broadcast(payload, exclude=self.username)
        else:
            for recipient in recipients:
                if recipient != self.username:
                    send_to_user(recipient, payload)

    def handle_private_chat(self, data):
        if not _can_chat_write(self) or not _rate_allow(self, "message", 12, 10.0):
            return
        message = _validated_message(self, data.get("message"))
        if message is None:
            return
        raw_target = data.get("target")
        if not isinstance(raw_target, (str, int)) or isinstance(raw_target, bool):
            self.send_error_msg("Target is required for private message")
            return
        target = sanitize_text(raw_target, CONFIG["max_username_length"]).strip()
        if not target:
            self.send_error_msg("Target is required for private message")
            return
        resolved_target = find_online_username(target)
        if not resolved_target:
            self.send_error_msg("User is not online", code="private_target_offline")
            return
        if _mutually_blocked(self.username,resolved_target):
            self.send_error_msg("Direct message unavailable",code="private_target_unavailable")
            return
        if resolved_target == self.username:
            self.send_error_msg("Cannot send private message to yourself")
            return
        stamp = time.time()
        payload = {"type": "private_chat", "from": self.username, "to": resolved_target, "message": message, "timestamp": stamp}
        if not send_to_user(resolved_target, payload):
            self.send_error_msg("User is not online", code="private_target_offline")
            return
        send_to_user(self.username, payload)
        _remember_dm_peer(self.username,resolved_target)
        _remember_dm_peer(resolved_target,self.username)
        audit = {"from": self.username, "to": resolved_target, "message": "Direct message (content private)", "timestamp": stamp}
        admin_dm_history.append(audit)
        broadcast_admin({"type": "admin_dm", **audit})

    def handle_group_list(self):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        if not _rate_allow(self,"group_list",8,10.0):
            return
        self.send({"type": "group_list", "groups": groups_for_user(self.username)})

    def handle_group_create(self, data):
        if not _can_chat_write(self) or not _rate_allow(self, "group_manage", 8, 15.0):
            return
        if sum(1 for group in group_chats.values() if self.username in group["members"] or self.username in group.get("pending", set())) >= CONFIG["max_groups_per_user"]:
            self.send_error_msg("Group chat limit reached")
            return
        name = _valid_group_name(self, data.get("name"))
        if name is None:
            return
        icon = _group_icon(data.get("icon", "users"))
        color = normalize_optional_chat_color(data.get("color", "78AAFF"))
        if not icon or not color:
            self.send_error_msg("Invalid group appearance", code="invalid_group_appearance")
            return

        raw_members = data.get("members")
        if not isinstance(raw_members, list):
            raw_members = []
        members = {self.username}

        group_id = uuid.uuid4().hex[:12]
        group = {
            "id": group_id,
            "name": name,
            "owner": self.username,
            "icon": icon,
            "color": color,
            "members": members,
            "pending": set(),
            "created_at": time.time(),
            "messages": deque(maxlen=100),
        }
        _group_init(group)
        _group_audit(group,"group_create",self.username,group_id)
        group_chats[group_id] = group
        for target in raw_members[:CONFIG["max_group_members"]]:
            resolved = find_online_username(target)
            if resolved and resolved != self.username and resolved not in group["members"] and not _mutually_blocked(self.username,resolved):
                if len(group["members"]) + len(group["pending"]) >= CONFIG["max_group_members"]:
                    break
                if sum(1 for item in group_chats.values() if resolved in item["members"] or resolved in item.get("pending", set())) >= CONFIG["max_groups_per_user"]:
                    continue
                group["pending"].add(resolved)
        snapshot = group_snapshot(group, False)
        for target in group["pending"]:
            send_to_user(target, {"type": "group_invite", "group": snapshot})
        push_group_update(group)
        schedule_state_save()

    def handle_group_invite(self,data):
        group,_=_group_actor(self,data,"invite_members",write=True,rate=True)
        if not group:return
        pending=group.setdefault("pending",set())
        if len(group["members"])+len(pending)>=CONFIG["max_group_members"]:
            self.send_error_msg("Group member limit reached")
            return
        target=find_online_username(data.get("target"))
        if not target:
            self.send_error_msg("User is not online")
            return
        if target in group["members"] or target in pending:return
        if target.casefold() in {name.casefold() for name in group["bans"]}:
            self.send_error_msg("That user is banned from this group",code="group_banned")
            return
        if sum(1 for item in group_chats.values() if target in item["members"] or target in item.get("pending",set()))>=CONFIG["max_groups_per_user"]:
            self.send_error_msg("Target group chat limit reached")
            return
        if _mutually_blocked(self.username,target):
            self.send_error_msg("Invitation unavailable",code="private_target_unavailable");return
        pending.add(target)
        send_to_user(target,{"type":"group_invite","group":group_snapshot(group,False)})
        _group_audit(group,"member_invite",self.username,target)
        push_group_update(group)
        schedule_state_save()

    def handle_group_accept(self, data):
        if not _can_chat_write(self) or not _rate_allow(self, "group_manage", 8, 15.0):
            return
        group_id = str(data.get("groupId") or "")
        group = group_chats.get(group_id)
        if not group:
            self.send_error_msg("Group chat not found")
            return
        _group_init(group)
        pending = group.setdefault("pending", set())
        if self.username.casefold() in {name.casefold() for name in group["bans"]}:
            pending.discard(self.username)
            self.send_error_msg("You are banned from this group",code="group_banned")
            return
        if self.username not in pending:
            if self.username in group["members"]:
                self.send({"type": "group_updated", "group": group_snapshot(group,viewer=self.username)})
            else:
                self.send_error_msg("Group invitation not found")
            return
        if len(group["members"]) >= CONFIG["max_group_members"]:
            self.send_error_msg("Group member limit reached")
            return
        if sum(1 for item in group_chats.values() if self.username in item["members"]) >= CONFIG["max_groups_per_user"]:
            self.send_error_msg("Group chat limit reached")
            return
        pending.discard(self.username)
        group["members"].add(self.username)
        _group_audit(group,"member_join",self.username,self.username)
        push_group_update(group)
        schedule_state_save()

    def handle_group_decline(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        group_id = str(data.get("groupId") or "")
        group = group_chats.get(group_id)
        if not group:
            self.send_error_msg("Group chat not found")
            return
        pending = group.setdefault("pending", set())
        if self.username in pending:
            pending.discard(self.username)
            push_group_update(group)
            schedule_state_save()

    def handle_group_leave(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        group_id = str(data.get("groupId") or "")
        group = group_chats.get(group_id)
        if not group or self.username not in group["members"]:
            self.send_error_msg("Group chat not found")
            return
        if group["owner"] == self.username:
            group_chats.pop(group_id, None)
            recipients = set(group["members"]) | set(group.get("pending", set()))
            for member in recipients:
                send_to_user(member, {"type": "group_removed", "groupId": group_id})
            schedule_state_save()
            return
        _group_init(group)
        _group_remove(group,self.username)
        _group_audit(group,"member_leave",self.username,self.username)
        push_group_update(group)
        schedule_state_save()

    def handle_group_update(self,data):
        group,_=_group_actor(self,data,"manage_group",write=True,rate=True)
        if not group:return
        updates={}
        if "name" in data:
            value=_valid_group_name(self,data["name"])
            if value is None:return
            updates["name"]=value
        if "description" in data:
            value=data["description"]
            if value=="":
                updates["description"]=""
            else:
                value=_validated_message(self,value,180)
                if value is None:return
                updates["description"]=value
        if "icon" in data:
            icon=_group_icon(data["icon"])
            if not icon:
                self.send_error_msg("Invalid group icon",code="invalid_group_appearance");return
            updates["icon"]=icon
        for key in ("color","bannerColor"):
            if key in data:
                color=normalize_optional_chat_color(data[key])
                if not color:
                    self.send_error_msg("Invalid group color",code="invalid_group_appearance");return
                updates[key]=color
        if "banner" in data:
            if not isinstance(data["banner"],str) or data["banner"] not in GROUP_BANNERS:
                self.send_error_msg("Invalid group banner",code="invalid_group_appearance");return
            updates["banner"]=data["banner"]
        if updates:
            group.update(updates)
            _group_audit(group,"group_update",self.username,group["id"])
            push_group_update(group)
            schedule_state_save()

    def handle_group_role_create(self,data):
        group,_=_group_actor(self,data,"manage_roles",write=True,rate=True)
        if not group:return
        if len(group["roles"])>=GROUP_MAX_ROLES:
            self.send_error_msg("Role limit reached",code="group_role_limit");return
        name=_valid_group_name(self,data.get("name"))
        if name is None:return
        color=normalize_optional_chat_color(data.get("color","78AAFF"))
        if not color:
            self.send_error_msg("Invalid role color",code="group_role_invalid");return
        if any(role["name"].casefold()==name.casefold() for role in group["roles"].values()):
            self.send_error_msg("Role name already exists",code="group_role_invalid");return
        presets={"member":{"view_channels":True,"send_messages":True},"moderator":{"view_channels":True,"send_messages":True,"invite_members":True,"moderate_messages":True,"timeout_members":True,"kick_members":True,"view_audit":True}}
        preset=data.get("preset")
        if preset is not None and (not isinstance(preset,str) or preset not in presets):
            self.send_error_msg("Unknown role preset",code="group_role_invalid");return
        wanted=data.get("permissions",presets.get(preset,{}))
        permissions=_group_valid_permissions(self,wanted)
        if permissions is None:return
        rank=_group_rank(group,self.username)
        next_pos=min(max(role["position"] for role in group["roles"].values())+1,rank-1,1000)
        position=_group_valid_position(data.get("position",next_pos))
        if not position or position>=rank or not _group_grant_allowed(group,self.username,permissions):
            self.send_error_msg("Cannot create a role equal to or above your own or grant permissions you lack",code="group_role_hierarchy");return
        rid=uuid.uuid4().hex[:12]
        group["roles"][rid]={"id":rid,"name":name,"color":color,"position":position,"permissions":permissions,"fixed":False}
        _group_audit(group,"role_create",self.username,rid)
        push_group_update(group);schedule_state_save()

    def handle_group_role_update(self,data):
        group,_=_group_actor(self,data,"manage_roles",write=True,rate=True)
        if not group:return
        rid=sanitize_text(data.get("roleId") or "",64)
        role=group["roles"].get(rid)
        if not role or not _group_role_control(group,self.username,role):
            self.send_error_msg("Role cannot be managed by you",code="group_role_hierarchy");return
        updates={}
        if "name" in data:
            name=_valid_group_name(self,data["name"])
            if name is None:return
            if rid=="everyone" and name!=role["name"] or any(other["id"]!=rid and other["name"].casefold()==name.casefold() for other in group["roles"].values()):
                self.send_error_msg("Role name cannot be changed",code="group_role_invalid");return
            updates["name"]=name
        if "color" in data:
            color=normalize_optional_chat_color(data["color"])
            if not color or rid=="everyone" and color!=role["color"]:
                self.send_error_msg("Invalid role color",code="group_role_invalid");return
            updates["color"]=color
        if "position" in data:
            position=0 if rid=="everyone" and not isinstance(data["position"],bool) and data["position"]==0 else _group_valid_position(data["position"])
            if position is None or rid=="everyone" and position!=0 or position>=_group_rank(group,self.username):
                self.send_error_msg("Role position is not allowed",code="group_role_hierarchy");return
            updates["position"]=position
        if "permissions" in data:
            permissions=_group_valid_permissions(self,data["permissions"])
            if permissions is None:return
            if not _group_grant_allowed(group,self.username,permissions):
                self.send_error_msg("Cannot grant permissions you lack",code="group_role_hierarchy");return
            updates["permissions"]=permissions
        if updates:
            role.update(updates)
            _group_audit(group,"role_update",self.username,rid)
            push_group_update(group);schedule_state_save()

    def handle_group_role_delete(self,data):
        group,_=_group_actor(self,data,"manage_roles",write=True,rate=True)
        if not group:return
        rid=sanitize_text(data.get("roleId") or "",64)
        role=group["roles"].get(rid)
        if not role or rid=="everyone" or not _group_role_control(group,self.username,role):
            self.send_error_msg("Role cannot be deleted by you",code="group_role_hierarchy");return
        group["roles"].pop(rid)
        for name,ids in group["member_roles"].items():
            group["member_roles"][name]=[item for item in ids if item!=rid]
        for channel in group["channels"].values():
            channel["roleIds"]=[item for item in channel["roleIds"] if item!=rid]
        _group_audit(group,"role_delete",self.username,rid)
        push_group_update(group);schedule_state_save()

    def handle_group_member_roles(self,data):
        group,_=_group_actor(self,data,"manage_roles",write=True,rate=True)
        if not group:return
        target=_group_find_member(group,data.get("target"))
        raw=data.get("roleIds")
        if not target or not _group_target_control(group,self.username,target) or not isinstance(raw,list) or len(raw)>GROUP_MAX_ROLES:
            self.send_error_msg("Member roles cannot be changed",code="group_role_hierarchy");return
        ids=[]
        for rid in raw:
            if rid=="everyone":continue
            if not isinstance(rid,str) or rid not in group["roles"] or not _group_role_control(group,self.username,group["roles"][rid]):
                self.send_error_msg("Role assignment is not allowed",code="group_role_hierarchy");return
            if rid not in ids:ids.append(rid)
        for rid in group["member_roles"].get(target,[]):
            if rid in group["roles"] and not _group_role_control(group,self.username,group["roles"][rid]):
                self.send_error_msg("Cannot remove a role above your authority",code="group_role_hierarchy");return
        group["member_roles"][target]=ids
        _group_audit(group,"member_roles",self.username,target)
        push_group_update(group);schedule_state_save()

    def _group_channel_updates(self,group,data,channel=None):
        updates={}
        if channel is None or "name" in data:
            name=_valid_group_name(self,data.get("name"))
            if name is None:return None
            if name.casefold()=="general" or any(c["name"].casefold()==name.casefold() and (not channel or c["id"]!=channel["id"]) for c in group["channels"].values()):
                self.send_error_msg("Room name already exists",code="group_channel_invalid");return None
            updates["name"]=name
        if channel is None or "category" in data:
            category=data.get("category","")
            if category!="":
                category=_validated_message(self,category,32)
                if category is None:return None
            if any(unicodedata.category(ch) in ("Cc","Cf") for ch in category):
                self.send_error_msg("Invalid room category",code="group_channel_invalid");return None
            updates["category"]=category
        if channel is None or "private" in data:
            private=data.get("private",False)
            if not isinstance(private,bool):
                self.send_error_msg("Invalid room visibility",code="group_channel_invalid");return None
            updates["private"]=private
        for field in ("roleIds","memberNames"):
            if channel is not None and field not in data:continue
            raw=data.get(field,[])
            if not isinstance(raw,list) or len(raw)>CONFIG["max_group_members"]:
                self.send_error_msg("Invalid room access list",code="group_channel_invalid");return None
            valid=[]
            for key in raw:
                if not isinstance(key,str):
                    self.send_error_msg("Invalid room access list",code="group_channel_invalid");return None
                if field=="roleIds":
                    value=key if key!="everyone" and key in group["roles"] else None
                else:
                    value=_group_find_member(group,key)
                if not value:
                    self.send_error_msg("Unknown role or member in room access list",code="group_channel_invalid");return None
                if value not in valid:valid.append(value)
            updates[field]=valid
        if "position" in data:
            pos=data["position"]
            if not isinstance(pos,int) or isinstance(pos,bool) or not 0<=pos<=1000:return None
            updates["position"]=pos
        return updates

    def handle_group_channel_create(self,data):
        group,_=_group_actor(self,data,"manage_channels",write=True,rate=True)
        if not group:return
        if len(group["channels"])>=GROUP_MAX_CHANNELS:
            self.send_error_msg("Room limit reached",code="group_channel_limit");return
        updates=self._group_channel_updates(group,data)
        if updates is None:return
        cid=uuid.uuid4().hex[:12]
        if updates["private"] and self.username!=group["owner"] and self.username not in updates["memberNames"]:
            updates["memberNames"].append(self.username)
        category=updates.get("category","").casefold()
        used={c.get("position",0) for c in group["channels"].values() if c.get("category","").casefold()==category}
        pos=updates.get("position")
        if not pos or pos in used:
            pos=next(i for i in range(1,1001) if i not in used)
        updates["position"]=pos
        group["channels"][cid]=dict(updates,id=cid,messages=deque(maxlen=100))
        _group_audit(group,"channel_create",self.username,cid,cid)
        push_group_update(group);schedule_state_save()

    def handle_group_channel_update(self,data):
        group,_=_group_actor(self,data,"manage_channels",write=True,rate=True)
        if not group:return
        cid=sanitize_text(data.get("channelId") or "",64)
        channel=group["channels"].get(cid)
        if not channel or not _group_can_view(group,self.username,cid):
            self.send_error_msg("Room not available",code="group_channel_denied");return
        updates=self._group_channel_updates(group,data,channel)
        if updates is None:return
        if updates:
            prior_category=channel.get("category","").casefold()
            category=updates.get("category",channel.get("category","")).casefold()
            others=[c for c in group["channels"].values() if c["id"]!=cid and c.get("category","").casefold()==category]
            used={c.get("position",0) for c in others}
            if category!=prior_category or "position" in updates:
                pos=updates.get("position")
                if not pos or category!=prior_category and pos in used:
                    pos=next(i for i in range(1,1001) if i not in used)
                elif category==prior_category:
                    other=next((c for c in others if c.get("position")==pos),None)
                    if other:
                        if not _group_can_view(group,self.username,other["id"]):return
                        other["position"]=channel.get("position",0)
                updates["position"]=pos
            channel.update(updates)
            _group_audit(group,"channel_update",self.username,cid,cid)
            push_group_update(group);schedule_state_save()

    def handle_group_channel_delete(self,data):
        group,_=_group_actor(self,data,"manage_channels",write=True,rate=True)
        if not group:return
        cid=sanitize_text(data.get("channelId") or "",64)
        if cid not in group["channels"] or not _group_can_view(group,self.username,cid):
            self.send_error_msg("Room not available",code="group_channel_denied");return
        group["channels"].pop(cid)
        _group_audit(group,"channel_delete",self.username,cid,cid)
        push_group_update(group);schedule_state_save()

    def handle_group_automod(self,data):
        group,_=_group_actor(self,data,"manage_automod",write=True,rate=True)
        if not group:return
        settings=dict(group["automod"])
        if "words" in data:
            words=data["words"]
            if not isinstance(words,list) or len(words)>GROUP_MAX_AUTOMOD_WORDS:
                self.send_error_msg("Too many AutoMod words",code="group_automod_invalid");return
            cleaned=[]
            normalized=set()
            for word in words:
                if not isinstance(word,str) or not 1<=len(word.strip())<=32 or not _q7(word):
                    self.send_error_msg("Invalid AutoMod word",code="group_automod_invalid");return
                term=_q7(word)
                if term not in normalized:
                    normalized.add(term);cleaned.append(sanitize_text(word,32).strip())
            settings["words"]=cleaned
        if "spamEnabled" in data:
            if not isinstance(data["spamEnabled"],bool):
                self.send_error_msg("Invalid spam setting",code="group_automod_invalid");return
            settings["spamEnabled"]=data["spamEnabled"]
        if "spamLimit" in data:
            limit=data["spamLimit"]
            if not isinstance(limit,int) or isinstance(limit,bool) or not 3<=limit<=20:
                self.send_error_msg("Spam limit must be 3 to 20 messages per 5 seconds",code="group_automod_invalid");return
            settings["spamLimit"]=limit
        group["automod"]=settings
        _group_audit(group,"automod_update",self.username,group["id"])
        push_group_update(group);schedule_state_save()

    def handle_group_invite_revoke(self,data):
        group,_=_group_actor(self,data,"invite_members",write=True,rate=True)
        if not group:return
        target_raw=data.get("target")
        target=next((name for name in group.get("pending",set()) if isinstance(target_raw,str) and name.casefold()==target_raw.strip().casefold()),None)
        if not target:
            self.send_error_msg("Invitation not found",code="group_invite_missing");return
        group["pending"].discard(target)
        send_to_user(target,{"type":"group_removed","groupId":group["id"]})
        _group_audit(group,"invite_revoke",self.username,target)
        push_group_update(group);schedule_state_save()

    def handle_group_remove_member(self,data):
        return self.handle_group_moderate(dict(data,action="kick"))

    def handle_group_moderate(self,data):
        action=sanitize_text(data.get("action") or "",32).casefold()
        perms={"timeout":"timeout_members","untimeout":"timeout_members","kick":"kick_members","ban":"ban_members","unban":"ban_members"}
        if action not in perms:
            self.send_error_msg("Unknown group moderation action",code="group_moderation_invalid");return
        group,_=_group_actor(self,data,perms[action],write=True,rate=True)
        if not group:return
        target_raw=data.get("target")
        if action=="unban":
            target=next((name for name in group["bans"] if isinstance(target_raw,str) and name.casefold()==target_raw.strip().casefold()),None)
            if not target:
                self.send_error_msg("Group ban not found",code="group_member_invalid");return
            row=group["bans"][target]
            if self.username!=group["owner"] and row.get("by")!=self.username and not _group_target_control(group,self.username,row.get("by")):
                self.send_error_msg("Cannot reverse that moderation action",code="group_role_hierarchy");return
            group["bans"].pop(target,None)
        else:
            target=_group_find_member(group,target_raw,pending=action in ("kick","ban"))
            if not target or not _group_target_control(group,self.username,target):
                self.send_error_msg("Member cannot be moderated by you",code="group_role_hierarchy");return
            reason=data.get("reason") or ""
            if not isinstance(reason,str) or len(reason)>200:
                self.send_error_msg("Invalid moderation reason",code="group_moderation_invalid");return
            if reason and not _q9(self,reason):
                return
            reason=sanitize_text(reason,200).strip()
            if action=="timeout":
                prior=_group_timeout(group,target)
                if prior and self.username!=group["owner"] and prior.get("by")!=self.username and not _group_target_control(group,self.username,prior.get("by")):
                    self.send_error_msg("Cannot replace that moderation action",code="group_role_hierarchy");return
                duration=_parse_mute_duration(data.get("duration"),data.get("durationUnit"))
                if duration is None:
                    self.send_error_msg("Timeout must be between 1 second and 30 days",code="invalid_duration");return
                group["timeouts"][target]={"username":target,"until":time.time()+duration,"reason":reason,"by":self.username}
            elif action=="untimeout":
                row=group["timeouts"].get(target)
                if not row:
                    self.send_error_msg("Group timeout not found",code="group_member_invalid");return
                if self.username!=group["owner"] and row.get("by")!=self.username and not _group_target_control(group,self.username,row.get("by")):
                    self.send_error_msg("Cannot reverse that moderation action",code="group_role_hierarchy");return
                group["timeouts"].pop(target,None)
            else:
                if action=="ban":
                    if len(group["bans"])>=200:
                        self.send_error_msg("Group ban list limit reached",code="group_member_invalid");return
                    group["bans"][target]={"username":target,"reason":reason,"at":time.time(),"by":self.username}
                _group_remove(group,target)
        _group_audit(group,"member_"+action,self.username,target)
        push_group_update(group);schedule_state_save()

    def handle_group_message(self,data):
        if not _rate_allow(self,"message",12,10.0):
            return
        group,info=_group_actor(self,data,write=True)
        if not group:return
        channel_id=sanitize_text(data.get("channelId") or "general",64)
        if not _group_can_send(group,self.username,channel_id) or channel_id!="general" and not _group_features_v5(self.username):
            self.send_error_msg("Room not available or you cannot send messages",code="group_channel_denied");return
        channel=_group_channel(group,channel_id)
        message=_validated_message(self,data.get("message"))
        if message is None or not _group_automod_allow(self,group,message,channel_id):return
        reply_id=sanitize_text(data.get("replyTo") or "",64).strip()
        reply=None
        if reply_id:
            reply=_group_reply_snapshot(_group_record(group,reply_id,channel_id))
            if not reply:
                self.send_error_msg("Reply target is no longer available",code="reply_target_missing");return
        presented_username,presented_display_name,presented_user_id=get_presented_identity(self.username,info)
        presentation=get_admin_presentation(info)
        record={"messageId":uuid.uuid4().hex[:20],"from":presented_username,"displayName":presented_display_name,
            "userId":presented_user_id,"authorUsername":self.username,"authorUserId":info.get("user_id"),
            "admin":bool(info.get("admin",False)),"disguised":presentation["disguised"],"showAdminTag":presentation["show_tag"],
            "rainbowMessages":presentation["rainbow"],"chatColor":normalize_chat_color(info.get("chat_color")),
            "chatColor2":normalize_optional_chat_color(info.get("chat_color2")),"message":message,"timestamp":time.time(),
            "reply":reply,"edited":False,"editedAt":None}
        channel["messages"].append(record)
        payload=dict(record,type="group_message" if channel_id=="general" else "group_channel_message",
            groupId=group["id"],groupName=group["name"],channelId=channel_id)
        _group_emit(group,payload,channel_id)
        _mention_notifications(self.username,message,record["messageId"],group,channel_id)
        schedule_state_save()

    def _send_targeted_by_user_id(self, payload, target):
        if target is None or target == "" or target == "all":
            broadcast(payload)
            return True
        try:
            target_id = int(target)
        except (TypeError, ValueError):
            self.send_error_msg("Invalid target")
            return False
        payload = dict(payload)
        payload["timestamp"] = time.time()
        msg = json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"
        sent_any = False
        for name, ws in list(connections.items()):
            uinfo = user_data.get(name, {})
            if uinfo.get("user_id") == target_id:
                try:
                    ws.write_message(msg)
                    sent_any = True
                except Exception:
                    pass
        if not sent_any:
            self.send_error_msg("Target not online")
            return False
        return True

    def handle_announcement(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized")
            return
        message = sanitize_text((data.get("message") or "").strip(), CONFIG["max_message_length"])
        if not message:
            self.send_error_msg("Message cannot be empty")
            return
        anonymous = bool(data.get("anonymous", False))
        broadcast({"type": "announcement", "from": "Admin" if anonymous else self.username, "message": message, "anonymous": anonymous})

    def handle_notify(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized")
            return
        message = sanitize_text((data.get("message") or "").strip(), CONFIG["max_message_length"])
        if not message:
            self.send_error_msg("Message cannot be empty")
            return
        duration = data.get("duration")
        try:
            duration = float(duration)
        except Exception:
            duration = 5.0
        if duration < 1:
            duration = 1.0
        if duration > 30:
            duration = 30.0
        target = data.get("target")
        anonymous = bool(data.get("anonymous", False))
        payload = {"type": "notify", "from": "Admin" if anonymous else self.username, "message": message, "duration": duration, "anonymous": anonymous}
        self._send_targeted_by_user_id(payload, target)

    def handle_notify2(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized")
            return
        message = sanitize_text((data.get("message") or "").strip(), CONFIG["max_message_length"])
        if not message:
            self.send_error_msg("Message cannot be empty")
            return
        target = data.get("target")
        anonymous = bool(data.get("anonymous", False))
        payload = {"type": "notify2", "from": "Admin" if anonymous else self.username, "message": message, "anonymous": anonymous}
        self._send_targeted_by_user_id(payload, target)

    def handle_notify3(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized")
            return
        message = sanitize_text((data.get("message") or "").strip(), CONFIG["max_message_length"])
        if not message:
            self.send_error_msg("Message cannot be empty")
            return
        target = data.get("target")
        anonymous = bool(data.get("anonymous", False))
        payload = {"type": "notify3", "from": "Admin" if anonymous else self.username, "message": message, "anonymous": anonymous}
        self._send_targeted_by_user_id(payload, target)

    async def handle_admin_disguise(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized")
            return

        query = sanitize_text(data.get("username") or data.get("target") or "", CONFIG["max_username_length"]).strip()
        if not query:
            self.send_error_msg("Missing Roblox username")
            return

        if query.lower() in ("off", "none", "reset", "clear"):
            info["appearance_username"] = None
            info["appearance_display_name"] = None
            info["appearance_user_id"] = None
            info["_saved_appearance_username"] = None
            info["_saved_appearance_display_name"] = None
            info["_saved_appearance_user_id"] = None
            save_admin_profile(self.username, info)
            refresh_user_presentation(self.username)
            self.send({"type": "admin_disguise_updated", "enabled": False})
            schedule_presence()
            schedule_state_save()
            return

        target_user_id, target_name, target_display = await fetch_roblox_user_by_name(query)
        if not target_user_id or not target_name:
            self.send_error_msg("Roblox user not found", code="disguise_user_not_found")
            return

        online_target = find_online_username(target_name)
        if online_target and online_target != self.username:
            self.send_error_msg("That Roblox identity is already represented by an online NA Chat user", code="disguise_identity_in_use")
            return

        info["appearance_username"] = target_name
        info["appearance_display_name"] = target_display or ""
        info["appearance_user_id"] = target_user_id
        info["_saved_appearance_username"] = target_name
        info["_saved_appearance_display_name"] = target_display or ""
        info["_saved_appearance_user_id"] = target_user_id
        save_admin_profile(self.username, info)
        refresh_user_presentation(self.username)
        self.send({
            "type": "admin_disguise_updated",
            "enabled": True,
            "username": target_name,
            "displayName": target_display or "",
            "userId": target_user_id,
        })
        schedule_presence()
        schedule_state_save()

    def handle_admin_presentation(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized")
            return

        if "showTag" in data:
            info["show_admin_tag"] = data.get("showTag") is True
        if "rainbowMessages" in data:
            info["rainbow_messages"] = data.get("rainbowMessages") is True

        save_admin_profile(self.username, info)
        refresh_user_presentation(self.username)
        presentation = get_admin_presentation(info)
        self.send({
            "type": "admin_presentation_updated",
            "showTag": bool(info.get("show_admin_tag", True)),
            "rainbowMessages": bool(info.get("rainbow_messages", True)),
            "effectiveShowTag": presentation["show_tag"],
            "effectiveRainbowMessages": presentation["rainbow"],
        })
        schedule_presence()
        schedule_state_save()

    def handle_admin_action(self, data):
        if not self.username:
            self.send_error_msg("Not registered")
            return
        info = user_data.get(self.username, {})
        if not info.get("admin"):
            self.send_error_msg("Not authorized for admin actions")
            return

        action = (data.get("action") or "").strip().lower()
        target = (data.get("target") or "").strip()
        duration = data.get("duration", 0)

        if not action:
            self.send_error_msg("Missing action")
            return

        if action in ("kick", "ban", "unban", "mute", "unmute", "hwid_ban", "unhwid_ban") and not target:
            self.send_error_msg("Missing target")
            return

        resolved_target = find_online_username(target) or target
        if resolved_target.lower() == self.username.lower() and action in ("ban", "kick", "hwid_ban"):
            self.send_error_msg("You cannot target yourself")
            return

        state_changed = False

        if action == "kick":
            ws = connections.get(resolved_target)
            if not ws:
                self.send_error_msg("Target not found")
            else:
                try:
                    ws.close(4000, "Kicked from NA Chat")
                except Exception:
                    pass
                broadcast({"type": "system", "message": f"{resolved_target} was kicked from NA Chat"})

        elif action == "ban":
            ban_user(resolved_target)
            state_changed = True
            ws = connections.get(resolved_target)
            if ws:
                try:
                    ws.close(4001, "Banned from NA Chat")
                except Exception:
                    pass
            broadcast({"type": "system", "message": f"{resolved_target} was banned from NA Chat"})

        elif action == "unban":
            unban_user(target)
            state_changed = True
            self.send({"type": "system", "message": f"{target} was unbanned from NA Chat"})

        elif action == "mute":
            duration = _parse_mute_duration(data.get("duration"), data.get("durationUnit"))
            if duration is None:
                self.send_error_msg("Mute duration must be from 1 second to 30 days", code="invalid_duration")
                return
            raw_reason = data.get("reason") or ""
            reason = sanitize_text(raw_reason, 200).strip()
            if reason and not _q9(self, reason):
                return
            mute_user(resolved_target, duration, reason=reason)
            state_changed = True
            reason_suffix = f" - {reason}" if reason else ""
            broadcast({"type": "system", "message": f"{resolved_target} was muted in NA Chat ({int(duration)}s){reason_suffix}"})

        elif action == "unmute":
            unmute_user(target)
            state_changed = True
            broadcast({"type": "system", "message": f"{target} was unmuted in NA Chat"})

        elif action == "hwid_ban":
            digest = get_known_hwid(resolved_target)
            if not digest:
                self.send_error_msg("No HWID is available for that user; their executor may not expose gethwid()", code="hwid_unavailable")
                return
            banned_hwids.add(digest)
            state_changed = True
            ws = connections.get(resolved_target)
            if ws:
                try:
                    ws.close(4003, "HWID banned from NA Chat")
                except Exception:
                    pass
            broadcast({"type": "system", "message": f"{resolved_target} was HWID banned from NA Chat"})

        elif action == "unhwid_ban":
            digest = get_known_hwid(target)
            if not digest or digest not in banned_hwids:
                self.send_error_msg("HWID ban not found", code="hwid_ban_not_found")
                return
            banned_hwids.discard(digest)
            state_changed = True
            self.send({"type": "system", "message": f"HWID ban removed for {target}"})

        elif action == "purge":
            try:
                count = int(data.get("count") or duration or 1)
            except Exception:
                count = 1
            count = max(1, min(CONFIG["max_chat_history"], count))
            purged = []
            for message_id in reversed(chat_message_order):
                record = chat_messages.get(message_id)
                if not record or record.get("deleted"):
                    continue
                record["deleted"] = True
                record["deleted_at"] = time.time()
                purged.append(message_id)
                if len(purged) >= count:
                    break
            if purged:
                broadcast({
                    "type": "messages_purged",
                    "messageIds": purged,
                    "count": len(purged),
                    "by": self.username,
                })
                schedule_state_save()
            self.send({"type": "system", "message": f"Purged {len(purged)} chat message(s)"})

        elif action == "refresh":
            pass
        else:
            self.send_error_msg("Unknown admin action")
            return

        if state_changed:
            schedule_state_save()
            broadcast_admin(get_admin_state())
        else:
            self.send(get_admin_state())


async def dispatch_message(client, data):
    if not isinstance(data, dict):
        client.send_error_msg("Invalid JSON")
        return

    t = data.get("type")
    if t == "register":
        if _current_chat_session(client):
            client.send_error_msg("Already registered", code="already_registered")
            return
        await client.handle_register(data)
        return
    if not _current_chat_session(client):
        client.send_error_msg("Not registered")
        return
    if t in ("group_role_create","group_role_update","group_role_delete","group_member_roles","group_channel_create","group_channel_update","group_channel_delete","group_automod","group_moderate","group_invite_revoke") and not _group_features_v5(client.username):
        client.send_error_msg("Update NA Chat to manage servers and rooms",code="group_client_outdated")
        return
    if t in ("set_user_blocked","get_block_list","profile_update","profile_get","message_reaction","message_pin","message_search","channel_favorite","group_invite_code_create","group_invite_code_revoke","group_invite_code_redeem"):
        return _chat_extension(client,data)
    if t == "chat":
        client.handle_chat(data)
    elif t == "edit_message":
        client.handle_edit_message(data)
    elif t == "delete_message":
        client.handle_delete_message(data)
    elif t == "heartbeat":
        client.handle_heartbeat()
    elif t == "get_users":
        client.handle_get_users()
    elif t == "get_users_admin":
        client.handle_get_users_admin()
    elif t == "set_executor_presence":
        info=_current_chat_session(client)
        enabled=data.get("enabled")
        if enabled is False:
            changed=bool(info.get("executor") or info.get("executor_reported"))
            info["executor"]=""
            info["executor_reported"]=False
            if changed:
                push_presence()
            return
        label=_reported_executor_label(data.get("label")) if enabled is True else None
        if not label or info.get("hidden"):
            client.send_error_msg("Executor sharing requires a valid reported label (1 to 40 characters) or must be turned off",code="invalid_presence")
            return
        if not _rate_allow(client,"label",6,10.0):
            return
        info["executor"]=label
        info["executor_reported"]=True
        schedule_presence()
    elif t == "set_hidden":
        client.handle_set_hidden(data)
    elif t == "set_activity_hidden":
        client.handle_set_activity_hidden(data)
    elif t == "set_chat_color":
        client.handle_set_chat_color(data)
    elif t == "typing":
        client.handle_typing(data)
    elif t == "private_chat":
        client.handle_private_chat(data)
    elif t == "group_list":
        client.handle_group_list()
    elif t == "group_create":
        client.handle_group_create(data)
    elif t == "group_invite":
        client.handle_group_invite(data)
    elif t == "group_accept":
        client.handle_group_accept(data)
    elif t == "group_decline":
        client.handle_group_decline(data)
    elif t == "group_leave":
        client.handle_group_leave(data)
    elif t == "group_message":
        client.handle_group_message(data)
    elif t == "group_update":
        client.handle_group_update(data)
    elif t == "group_remove_member":
        client.handle_group_remove_member(data)
    elif t == "group_invite_revoke":
        client.handle_group_invite_revoke(data)
    elif t == "group_role_create":
        client.handle_group_role_create(data)
    elif t == "group_role_update":
        client.handle_group_role_update(data)
    elif t == "group_role_delete":
        client.handle_group_role_delete(data)
    elif t == "group_member_roles":
        client.handle_group_member_roles(data)
    elif t == "group_channel_create":
        client.handle_group_channel_create(data)
    elif t == "group_channel_update":
        client.handle_group_channel_update(data)
    elif t == "group_channel_delete":
        client.handle_group_channel_delete(data)
    elif t == "group_automod":
        client.handle_group_automod(data)
    elif t == "group_moderate":
        client.handle_group_moderate(data)
    elif t == "announcement":
        client.handle_announcement(data)
    elif t == "notify":
        client.handle_notify(data)
    elif t == "notify2":
        client.handle_notify2(data)
    elif t == "notify3":
        client.handle_notify3(data)
    elif t == "admin_disguise":
        await client.handle_admin_disguise(data)
    elif t == "admin_presentation":
        client.handle_admin_presentation(data)
    elif t == "admin_action":
        client.handle_admin_action(data)
    else:
        client.send_error_msg("Unknown type: " + str(t))


class HttpClient(IntegrationHandler):
    """A small adapter that gives HTTP polling clients the same interface as WebSockets."""

    def __init__(self, client_id, ip):
        self.client_id = client_id
        self.ip = ip
        self.username = None
        self.closed = False
        self.last_seen = time.time()
        self.queue = deque()
        self.queue_event = asyncio.Event()

    def write_message(self, message, *args, **kwargs):
        if not self.closed:
            self.queue.append(message)
            self.queue_event.set()

    def close(self, code=None, reason=None):
        if self.closed:
            return
        self.closed = True
        self.queue_event.set()
        http_clients.pop(self.client_id, None)
        self.on_close()


def decode_request_body(request):
    try:
        raw = request.body.decode("utf-8") if request.body else "{}"
        data = json.loads(raw)
    except Exception:
        raise tornado.web.HTTPError(400, reason="Invalid JSON")
    if not isinstance(data, dict):
        raise tornado.web.HTTPError(400, reason="JSON object required")
    return data


class AxxumRegisterHandler(tornado.web.RequestHandler):
    async def post(self):
        data = decode_request_body(self.request)
        client_id = uuid.uuid4().hex
        client = HttpClient(client_id, self.request.remote_ip)
        http_clients[client_id] = client
        await dispatch_message(client, data)
        client.last_seen = time.time()
        self.set_header("Content-Type", "application/json")
        self.write({"clientId": client_id})


class AxxumPollHandler(tornado.web.RequestHandler):
    async def get(self):
        client_id = self.get_query_argument("clientId", default="")
        client = http_clients.get(client_id)
        if not client or client.closed:
            self.set_status(404)
            self.finish("Unknown clientId")
            return

        client.last_seen = time.time()

        if not client.queue:
            client.queue_event.clear()
            if not client.queue and not client.closed:
                try:
                    await asyncio.wait_for(client.queue_event.wait(), timeout=20.0)
                except asyncio.TimeoutError:
                    pass

        if client.closed:
            self.set_status(404)
            self.finish("Unknown clientId")
            return

        client.last_seen = time.time()
        messages = []
        while client.queue:
            raw = client.queue.popleft()
            try:
                messages.append(json.loads(raw))
            except Exception:
                continue

        if not client.queue:
            client.queue_event.clear()

        if not messages:
            self.set_status(204)
            self.set_header("Cache-Control", "no-store")
            self.finish()
            return

        self.set_header("Content-Type", "application/json")
        self.set_header("Cache-Control", "no-store")
        self.write(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


class AxxumSendHandler(tornado.web.RequestHandler):
    async def post(self):
        client_id = self.get_query_argument("clientId", default="")
        client = http_clients.get(client_id)
        if not client or client.closed:
            self.set_status(404)
            self.finish("Unknown clientId")
            return

        data = decode_request_body(self.request)
        client.last_seen = time.time()
        await dispatch_message(client, data)
        self.write("OK")


class AxxumDisconnectHandler(tornado.web.RequestHandler):
    def post(self):
        client_id = self.get_query_argument("clientId", default="")
        client = http_clients.get(client_id)
        if client:
            client.close(1000, "Client disconnected")
        self.write("OK")

class StatsHandler(tornado.web.RequestHandler):
    def get(self):
        websocket_users = 0
        http_users = 0
        online = 0
        for name, info in user_data.items():
            if connections.get(name) is not info.get("connection"):
                continue
            online += 1
            if info.get("transport") == "http":
                http_users += 1
            else:
                websocket_users += 1

        queued_http_messages = sum(len(client.queue) for client in http_clients.values() if not client.closed)
        self.set_header("Content-Type", "application/json")
        self.set_header("Cache-Control", "no-store")
        self.write({
            "online": online,
            "websocket": websocket_users,
            "httpFallback": http_users,
            "httpClients": sum(1 for client in http_clients.values() if not client.closed),
            "queuedHttpMessages": queued_http_messages,
            "presencePending": PRESENCE_UPDATE_HANDLE is not None,
            "presenceDelay": roaming.presence_delay(),
        })


class HealthHandler(tornado.web.RequestHandler):
    def get(self):
        self.write("OK")

def make_app():
    return tornado.web.Application([
        (r"/axxum/?$", IntegrationHandler),
        (r"/axxum/register$", AxxumRegisterHandler),
        (r"/axxum/poll$", AxxumPollHandler),
        (r"/axxum/send$", AxxumSendHandler),
        (r"/axxum/disconnect$", AxxumDisconnectHandler),
        (r"/stats$", StatsHandler),
        (r"/healthz$", HealthHandler),
    ], compress_response=True)

def cleanup_inactive_users():
    timeout = CONFIG["heartbeat_timeout"]
    now = time.time()
    to_remove = []
    for name, data in list(user_data.items()):
        ws = connections.get(name)
        if not ws or data.get("connection") is not ws:
            continue
        last_seen = data.get("last_seen", now)
        if now - last_seen > timeout:
            to_remove.append((name, ws))

    for name, ws in to_remove:
        print("Removing inactive user", name)
        if connections.get(name) is ws:
            connections.pop(name, None)
        info = user_data.get(name)
        if info and info.get("connection") is ws:
            user_data.pop(name, None)
        try:
            ws.close(1000, "Inactive timeout")
        except Exception:
            pass

    for client_id, client in list(http_clients.items()):
        if client.closed or now - client.last_seen > timeout:
            client.close(1000, "Inactive timeout")

    if to_remove:
        schedule_presence()

def install_shutdown_handler(server, loop):
    def stop():
        server.stop()
        loop.stop()

    def schedule_stop(_signum, _frame):
        loop.add_callback_from_signal(stop)

    signal.signal(signal.SIGTERM, schedule_stop)
    signal.signal(signal.SIGINT, schedule_stop)

def run_server(port, address="0.0.0.0"):
    app = make_app()
    server = app.listen(port, address=address)
    loop = tornado.ioloop.IOLoop.current()
    install_shutdown_handler(server, loop)
    tornado.ioloop.PeriodicCallback(cleanup_inactive_users, 10000).start()
    print("=" * 50)
    print(f"Server started on port {port} ..")
    print("=" * 50)
    try:
        loop.start()
    finally:
        _save_state_now()


if __name__ == "__main__":
    run_server(int(os.environ.get("PORT", "8000")))

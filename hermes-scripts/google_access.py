#!/usr/bin/env python3
"""Google Calendar and Drive for Hermes. Standard library only, prints JSON.

    google_access.py status | auth-url | auth-code <URL> | revoke
    google_access.py calendars
    google_access.py events [--from YYYY-MM-DD] [--days N] [--query TEXT]
    google_access.py create --title T --start S [--end E] [--calendar ID] [--location L] [--description D] [--yes]
    google_access.py update --id ID [--calendar ID] [--title T] [--start S --end E] [--location L] [--description D] [--yes]
    google_access.py find <words> [--max N]
    google_access.py read <file id>
    google_access.py save --name NAME --file PATH [--id ID] [--yes]

Why not the bundled google-workspace skill: its setup always asks for Gmail and full Drive access.
SCOPES below are the limit, and Google enforces them: events can be changed, all of Drive can be
read, but only files this app created can be written. create, update and save only show a preview
unless --yes is given. There is no delete, no sharing and no invitation of guests, on purpose.

The OAuth client comes from GOOGLE_OAUTH_CLIENT_ID / GOOGLE_OAUTH_CLIENT_SECRET (Railway
variables); `sync-client` copies it at boot to $HERMES_HOME/google/, next to the token, because
Hermes may not hand its environment to terminal commands.
"""
import argparse
import base64
import datetime as dt
import hashlib
import json
import mimetypes
import os
import secrets
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/drive.file",
]
TZ = ZoneInfo("Europe/Berlin")
REDIRECT = "http://localhost:1"  # nothing listens there; the user copies the URL from the browser
AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
CAL = "https://www.googleapis.com/calendar/v3"
DRIVE = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3/files"
FILE_FIELDS = "id,name,mimeType,modifiedTime,size,webViewLink"
EXPORT = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}
MAX_CHARS = 40000
MAX_BYTES = 20 * 1024 * 1024


class Problem(Exception):
    def __init__(self, status, note):
        super().__init__(note)
        self.status, self.note = status, note


def home():
    return Path(os.environ.get("HERMES_HOME", "/data/.hermes")) / "google"


def load(name):
    try:
        return json.loads((home() / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def store(name, data):
    """Write a file only the Hermes user can read. At boot this runs as root, so hand it over."""
    folder = home()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".")  # created with mode 0600
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    if os.geteuid() == 0:
        owner = folder.parent.stat()
        os.chown(folder, owner.st_uid, owner.st_gid, follow_symlinks=False)
        os.chown(tmp, owner.st_uid, owner.st_gid)
    os.replace(tmp, folder / name)


def http(method, url, headers=None, body=None):
    """One request. Returns (status, bytes). Tests replace this function."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return res.status, res.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        raise Problem("UNREACHABLE", f"Google not reachable: {exc}")


def client():
    cid = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    secret = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    if cid and secret:
        return {"id": cid, "secret": secret}
    saved = load("client.json")
    if saved.get("id") and saved.get("secret"):
        return saved
    raise Problem("NO_CLIENT", "GOOGLE_OAUTH_CLIENT_ID and GOOGLE_OAUTH_CLIENT_SECRET are not set in Railway.")


def token_call(fields):
    c = client()
    form = {"client_id": c["id"], "client_secret": c["secret"], **fields}
    code, raw = http("POST", TOKEN, {"Content-Type": "application/x-www-form-urlencoded"},
                     urllib.parse.urlencode(form).encode())
    try:
        data = json.loads(raw)
    except ValueError:
        data = {}
    if code != 200:
        error = data.get("error", f"HTTP {code}")
        if error == "invalid_grant":
            raise Problem("LOGIN_NEEDED", "Google no longer accepts this login. Start again with auth-url.")
        raise Problem("LOGIN_FAILED", f"Google refused the login: {error}")
    return data


def keep(data, old=None):
    old = old or {}
    token = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or old.get("refresh_token"),
        "expires_at": time.time() + int(data.get("expires_in", 3600)),
        "scopes": data["scope"].split() if data.get("scope") else old.get("scopes", []),
    }
    store("token.json", token)
    return token


def access_token():
    token = load("token.json")
    if not token.get("refresh_token"):
        raise Problem("LOGIN_NEEDED", "Google is not connected yet. Start with auth-url.")
    if token.get("expires_at", 0) < time.time() + 60:
        token = keep(token_call({"grant_type": "refresh_token", "refresh_token": token["refresh_token"]}), token)
    return token["access_token"]


def api(method, url, params=None, body=None, raw=False, ctype="application/json"):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"Bearer {access_token()}"}
    if body is not None:
        headers["Content-Type"] = ctype
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
    code, data = http(method, url, headers, body)
    if code >= 400:
        try:
            note = json.loads(data)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            note = f"HTTP {code}"
        status = {401: "LOGIN_NEEDED", 403: "NOT_ALLOWED", 404: "NOT_FOUND"}.get(code, "GOOGLE_ERROR")
        raise Problem(status, note)
    return data if raw else json.loads(data or b"{}")


def pages(url, params, key, limit):
    items, page = [], None
    while True:
        data = api("GET", url, {**params, **({"pageToken": page} if page else {})})
        items += data.get(key, [])
        page = data.get("nextPageToken")
        if not page or len(items) >= limit:
            return items[:limit], bool(page) or len(items) > limit


# Login ---------------------------------------------------------------------

def sync_client(_):
    cid = os.environ.get("GOOGLE_OAUTH_CLIENT_ID", "").strip()
    secret = os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()
    if not (cid and secret):
        return {"status": "SKIPPED", "note": "no Google client in the environment"}
    store("client.json", {"id": cid, "secret": secret})
    return {"status": "OK"}


def auth_url(_):
    c = client()
    verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
    store("pending.json", {"verifier": verifier, "state": state})
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urllib.parse.urlencode({
        "client_id": c["id"], "redirect_uri": REDIRECT, "response_type": "code",
        "scope": " ".join(SCOPES), "access_type": "offline", "prompt": "consent",
        "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })
    return {"status": "OK", "auth_url": f"{AUTH}?{query}"}


def auth_code(args):
    pending = load("pending.json")
    if not pending.get("verifier"):
        raise Problem("LOGIN_FAILED", "No login is open. Start with auth-url.")
    query = urllib.parse.parse_qs(urllib.parse.urlparse(args.url.strip()).query)
    if query.get("error"):
        raise Problem("LOGIN_FAILED", f"Google said: {query['error'][0]}")
    if not query.get("code"):
        raise Problem("LOGIN_FAILED", "Need the whole address from the browser, starting with http://localhost:1/")
    if not secrets.compare_digest(query.get("state", [""])[0].encode(), pending["state"].encode()):
        raise Problem("LOGIN_FAILED", "This address belongs to an older login. Use the newest link.")
    data = token_call({"grant_type": "authorization_code", "code": query["code"][0],
                       "redirect_uri": REDIRECT, "code_verifier": pending["verifier"]})
    if not data.get("refresh_token"):
        raise Problem("LOGIN_FAILED", "Google sent no lasting login. Start again with auth-url.")
    keep(data)
    (home() / "pending.json").unlink(missing_ok=True)
    return status(args)


def status(_):
    client()
    access_token()
    granted = load("token.json").get("scopes", [])
    missing = [s.rsplit("/", 1)[-1] for s in SCOPES if s not in granted]
    return {"status": "PARTIAL" if missing else "CONNECTED", "missing": missing}


def revoke(_):
    token = load("token.json").get("refresh_token")
    if not token:
        return {"status": "OK", "note": "Google was not connected."}
    code, _raw = http("POST", REVOKE, {"Content-Type": "application/x-www-form-urlencoded"},
                      urllib.parse.urlencode({"token": token}).encode())
    (home() / "token.json").unlink(missing_ok=True)
    if code != 200:
        return {"status": "LOCAL_ONLY", "note": "Login deleted here. Google did not confirm; "
                "remove it at https://myaccount.google.com/connections"}
    return {"status": "OK"}


# Calendar ------------------------------------------------------------------

def cal_url(calendar, event=None):
    url = f"{CAL}/calendars/{urllib.parse.quote(calendar, safe='')}/events"
    return f"{url}/{urllib.parse.quote(event, safe='')}" if event else url


def calendar_list():
    items, _ = pages(f"{CAL}/users/me/calendarList", {"maxResults": 250}, "items", 250)
    return items


def calendars(_):
    return {"status": "OK", "calendars": [
        {"id": c["id"], "name": c.get("summaryOverride") or c.get("summary"), "primary": c.get("primary", False),
         "writable": c.get("accessRole") in ("owner", "writer"), "shown": c.get("selected", False)}
        for c in calendar_list()]}


def show(event, calendar=None):
    start, end = event.get("start", {}), event.get("end", {})
    out = {"id": event.get("id"), "title": event.get("summary", "(ohne Titel)"),
           "start": start.get("dateTime") or start.get("date"), "end": end.get("dateTime") or end.get("date"),
           "all_day": "date" in start}
    if out["all_day"] and out["end"]:  # Google's end date is the day after the last day
        out["end"] = (dt.date.fromisoformat(out["end"]) - dt.timedelta(days=1)).isoformat()
    out.update({k: event[k] for k in ("location", "description") if event.get(k)})
    if event.get("recurringEventId"):
        out["recurring"] = True
    if calendar:
        out["calendar"], out["calendar_id"] = calendar
    return out


def day(value):
    try:
        return dt.date.fromisoformat(value)
    except ValueError:
        raise Problem("BAD_DATE", f"{value!r} is not a date like 2027-01-03")


def events(args):
    first = day(args.start) if args.start else dt.datetime.now(TZ).date()
    midnight = dt.datetime.combine(first, dt.time(), TZ)
    params = {"timeMin": midnight.isoformat(), "singleEvents": "true", "orderBy": "startTime", "maxResults": 250,
              "timeMax": dt.datetime.combine(first + dt.timedelta(days=args.days), dt.time(), TZ).isoformat()}
    if args.query:
        params["q"] = args.query
    found, failed, more = [], [], False
    for c in calendar_list():
        if not (c.get("selected") or c.get("primary")):
            continue
        name = c.get("summaryOverride") or c.get("summary")
        try:
            items, cut = pages(cal_url(c["id"]), params, "items", 250)
        except Problem as exc:
            if exc.status in ("LOGIN_NEEDED", "UNREACHABLE"):
                raise
            failed.append(name)
            continue
        more = more or cut
        found += [show(e, (name, c["id"])) for e in items if e.get("status") != "cancelled"]
    found.sort(key=lambda e: dt.datetime.fromisoformat(e["start"]).replace(tzinfo=TZ)
               if e["all_day"] else dt.datetime.fromisoformat(e["start"]))
    return {"status": "PARTIAL" if failed or more else "OK", "today": dt.datetime.now(TZ).date().isoformat(),
            "from": first.isoformat(), "days": args.days, "events": found, "unreadable_calendars": failed, "more": more}


def when(start, end):
    """Berlin time unless an offset is given. Dates without a time are all-day, end included."""
    if len(start) == 10:
        first = day(start)
        last = day(end) if end else first
        if last < first:
            raise Problem("BAD_DATE", "The end is before the start.")
        return ({"date": first.isoformat(), "dateTime": None, "timeZone": None},
                {"date": (last + dt.timedelta(days=1)).isoformat(), "dateTime": None, "timeZone": None})
    try:
        a = dt.datetime.fromisoformat(start)
        a = a if a.tzinfo else a.replace(tzinfo=TZ)
        b = dt.datetime.fromisoformat(end) if end else a + dt.timedelta(hours=1)
        b = b if b.tzinfo else b.replace(tzinfo=TZ)
    except ValueError:
        raise Problem("BAD_DATE", "Use 2027-01-03T18:00, or 2027-01-03 for a whole day.")
    if b <= a:
        raise Problem("BAD_DATE", "The end is not after the start.")
    return tuple({"dateTime": x.isoformat(), "timeZone": "Europe/Berlin", "date": None} for x in (a, b))


def clean(body):
    """Show the user a preview without the nulls that switch between timed and all-day."""
    return {k: {i: j for i, j in v.items() if j is not None} if isinstance(v, dict) else v for k, v in body.items()}


def texts(args):
    fields = {"summary": args.title, "location": args.location, "description": args.description}
    return {k: v for k, v in fields.items() if v is not None}


def create(args):
    body = texts(args)
    body["start"], body["end"] = when(args.start, args.end)
    body = clean(body)
    if not args.yes:
        return {"status": "PREVIEW", "note": "Nothing created. Ask the user, then repeat with --yes.",
                "calendar_id": args.calendar, "event": show(body)}
    done = api("POST", cal_url(args.calendar), body=body)
    return {"status": "CREATED", "event": show(done), "link": done.get("htmlLink")}


def update(args):
    body = texts(args)
    if args.start:
        body["start"], body["end"] = when(args.start, args.end)
    elif args.end:
        raise Problem("BAD_DATE", "To change the end, give --start as well.")
    if not body:
        raise Problem("NOTHING_TO_DO", "No change given.")
    old = api("GET", cal_url(args.calendar, args.id))
    if args.start and not args.end:  # moved: keep the length
        o = show(old)
        if not o["all_day"] and len(args.start) > 10:
            length = dt.datetime.fromisoformat(o["end"]) - dt.datetime.fromisoformat(o["start"])
            begin = dt.datetime.fromisoformat(body["start"]["dateTime"]).astimezone(dt.timezone.utc)
            body["end"]["dateTime"] = (begin + length).astimezone(TZ).isoformat()
        elif o["all_day"] and len(args.start) == 10:
            length = day(o["end"]) - day(o["start"])
            body["start"], body["end"] = when(args.start, (day(args.start) + length).isoformat())
    if not args.yes:
        return {"status": "PREVIEW", "note": "Nothing changed. Ask the user, then repeat with --yes.",
                "before": show(old), "after": show({**old, **clean(body)})}
    # sendUpdates=none: guests of an existing event get no mail from Hermes.
    done = api("PATCH", cal_url(args.calendar, args.id), {"sendUpdates": "none"}, body)
    return {"status": "UPDATED", "event": show(done), "link": done.get("htmlLink")}


# Drive ---------------------------------------------------------------------

def find(args):
    words = " ".join(args.words).replace("\\", "\\\\").replace("'", "\\'")
    data = api("GET", f"{DRIVE}/files", {
        "q": f"(name contains '{words}' or fullText contains '{words}') and trashed = false",
        "pageSize": args.max, "fields": f"nextPageToken,files({FILE_FIELDS})",
        "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"})
    return {"status": "OK", "files": data.get("files", []), "more": bool(data.get("nextPageToken"))}


def read(args):
    url = f"{DRIVE}/files/{urllib.parse.quote(args.id, safe='')}"
    meta = api("GET", url, {"fields": FILE_FIELDS, "supportsAllDrives": "true"})
    mime = meta["mimeType"]
    if mime in EXPORT:
        raw = api("GET", f"{url}/export", {"mimeType": EXPORT[mime]}, raw=True)
    elif mime.startswith("application/vnd.google-apps"):
        raise Problem("NOT_READABLE", f"{meta['name']} ({mime}) has no text to read.")
    elif int(meta.get("size", 0)) > MAX_BYTES:
        raise Problem("TOO_LARGE", f"{meta['name']} is larger than 20 MB.")
    else:
        raw = api("GET", url, {"alt": "media", "supportsAllDrives": "true"}, raw=True)
        if not (mime.startswith("text/") or mime in ("application/json", "application/xml")):
            folder = home() / "downloads"
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
            name = "".join(ch if ch.isalnum() or ch in ".-_ " else "_" for ch in meta["name"]).lstrip(".") or "file"
            path = folder / name
            path.write_bytes(raw)
            return {"status": "DOWNLOADED", "file": meta, "path": str(path)}
    text = raw.decode("utf-8-sig", errors="replace")
    return {"status": "OK", "file": meta, "text": text[:MAX_CHARS], "cut": len(text) > MAX_CHARS}


def save(args):
    path = Path(args.file)
    if home().resolve() in path.resolve().parents and path.resolve().parent.name != "downloads":
        raise Problem("NOT_ALLOWED", "The Google login files are never uploaded.")
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise Problem("NOT_FOUND", str(exc))
    if len(content) > MAX_BYTES:
        raise Problem("TOO_LARGE", "The file is larger than 20 MB.")
    if not args.yes:
        return {"status": "PREVIEW", "note": "Nothing saved. Ask the user, then repeat with --yes.",
                "name": args.name, "bytes": len(content), "replaces": args.id}
    mime = mimetypes.guess_type(args.name)[0] or "application/octet-stream"
    mark = f"hermes{secrets.token_hex(16)}"
    body = (f"--{mark}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps({'name': args.name})}\r\n"
            f"--{mark}\r\nContent-Type: {mime}\r\n\r\n").encode() + content + f"\r\n--{mark}--".encode()
    url = f"{UPLOAD}/{urllib.parse.quote(args.id, safe='')}" if args.id else UPLOAD
    done = api("PATCH" if args.id else "POST", url, {"uploadType": "multipart", "fields": FILE_FIELDS}, body,
               ctype=f"multipart/related; boundary={mark}")
    return {"status": "SAVED", "file": done}


def parser():
    p = argparse.ArgumentParser(description="Google Calendar and Drive for Hermes")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, func):
        s = sub.add_parser(name)
        s.set_defaults(func=func)
        return s

    for name, func in (("sync-client", sync_client), ("auth-url", auth_url), ("status", status),
                       ("revoke", revoke), ("calendars", calendars)):
        add(name, func)
    add("auth-code", auth_code).add_argument("url")
    s = add("events", events)
    s.add_argument("--from", dest="start")
    s.add_argument("--days", type=int, default=7, choices=range(1, 367), metavar="1-366")
    s.add_argument("--query")
    for name, func in (("create", create), ("update", update)):
        s = add(name, func)
        s.add_argument("--title", required=name == "create")
        s.add_argument("--start", required=name == "create")
        s.add_argument("--end")
        s.add_argument("--location")
        s.add_argument("--description")
        s.add_argument("--calendar", default="primary")
        s.add_argument("--yes", action="store_true")
        if name == "update":
            s.add_argument("--id", required=True)
    s = add("find", find)
    s.add_argument("words", nargs="+")
    s.add_argument("--max", type=int, default=10)
    add("read", read).add_argument("id")
    s = add("save", save)
    s.add_argument("--name", required=True)
    s.add_argument("--file", required=True)
    s.add_argument("--id")
    s.add_argument("--yes", action="store_true")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        out, code = args.func(args), 0
    except Problem as exc:
        out, code = {"status": exc.status, "note": exc.note}, 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    sys.exit(main())

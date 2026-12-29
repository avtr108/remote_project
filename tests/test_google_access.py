import contextlib
import importlib.util
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("google_access", ROOT / "hermes-scripts" / "google_access.py")
ga = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ga)

ENV = {"GOOGLE_OAUTH_CLIENT_ID": "cid", "GOOGLE_OAUTH_CLIENT_SECRET": "sec"}
EVENT = {"id": "e1", "summary": "Zahnarzt", "htmlLink": "L",
         "start": {"dateTime": "2027-01-05T09:00:00+01:00"}, "end": {"dateTime": "2027-01-05T09:30:00+01:00"}}


class GoogleAccess(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"HERMES_HOME": tmp.name, **ENV})
        env.start()
        self.addCleanup(env.stop)
        self.calls, self.answers = [], {}
        fake = mock.patch.object(ga, "http", self.http)
        fake.start()
        self.addCleanup(fake.stop)

    def http(self, method, url, headers=None, body=None):
        self.calls.append((method, url, body))
        for (m, part), answer in self.answers.items():
            if m == method and part in url:
                code, data = answer
                return code, data if isinstance(data, bytes) else json.dumps(data).encode()
        self.fail(f"unexpected request {method} {url}")

    def run_cmd(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = ga.main(list(argv))
        return code, json.loads(out.getvalue())

    def connect(self, **extra):
        ga.store("token.json", {"access_token": "at", "refresh_token": "rt", "expires_at": 9e12,
                                "scopes": ga.SCOPES, **extra})

    def test_login_asks_only_for_calendar_and_limited_drive(self):
        _, res = self.run_cmd("auth-url")
        q = parse_qs(urlparse(res["auth_url"]).query)
        self.assertEqual({s.rsplit("/", 1)[-1] for s in q["scope"][0].split()},
                         {"calendar.events", "calendar.calendarlist.readonly", "drive.readonly", "drive.file"})
        self.assertNotIn("sec", q.get("client_secret", []))
        self.answers[("POST", ga.TOKEN)] = 200, {"access_token": "a", "refresh_token": "r", "expires_in": 3600,
                                                 "scope": " ".join(ga.SCOPES)}
        code, res = self.run_cmd("auth-code", f"http://localhost:1/?state={q['state'][0]}&code=4/x&scope=y")
        self.assertEqual((code, res["status"]), (0, "CONNECTED"))
        self.assertIn(b"code_verifier=", self.calls[0][2])
        self.assertEqual(stat.S_IMODE((self.home / "google/token.json").stat().st_mode), 0o600)
        self.assertFalse((self.home / "google/pending.json").exists())

    def test_wrong_state_and_missing_client_are_refused(self):
        self.run_cmd("auth-url")
        self.assertEqual(self.run_cmd("auth-code", "http://localhost:1/?state=no&code=c")[1]["status"], "LOGIN_FAILED")
        self.assertEqual(self.calls, [])
        with mock.patch.dict(os.environ, {k: "" for k in ENV}):
            self.assertEqual(self.run_cmd("auth-url")[1]["status"], "NO_CLIENT")

    def test_client_from_boot_works_without_environment(self):
        self.assertEqual(self.run_cmd("sync-client")[1]["status"], "OK")
        with mock.patch.dict(os.environ, {k: "" for k in ENV}):
            self.assertEqual(self.run_cmd("sync-client")[1]["status"], "SKIPPED")
            self.assertEqual(ga.client(), {"id": "cid", "secret": "sec"})

    def test_refresh_keeps_refresh_token_and_revoked_login_is_named(self):
        self.connect(expires_at=0)
        self.answers[("POST", ga.TOKEN)] = 200, {"access_token": "new", "expires_in": 3600}
        self.assertEqual(self.run_cmd("status")[1]["status"], "CONNECTED")
        self.assertEqual(ga.load("token.json")["refresh_token"], "rt")
        self.connect(expires_at=0)
        self.answers[("POST", ga.TOKEN)] = 400, {"error": "invalid_grant"}
        self.assertEqual(self.run_cmd("events")[1]["status"], "LOGIN_NEEDED")

    def test_events_merge_visible_calendars_and_report_gaps(self):
        self.connect()
        self.answers = {
            ("GET", "calendarList"): (200, {"items": [
                {"id": "me@x", "summary": "Ich", "primary": True, "selected": True},
                {"id": "b#c", "summary": "Kaputt", "selected": True}, {"id": "h", "summary": "Aus"}]}),
            ("GET", "me%40x/events"): (200, {"items": [EVENT, {
                "id": "e2", "summary": "Urlaub", "start": {"date": "2027-01-05"}, "end": {"date": "2027-01-07"}}]}),
            ("GET", "b%23c/events"): (404, {"error": {"message": "nope"}}),
        }
        _, res = self.run_cmd("events", "--from", "2027-01-05", "--days", "1")
        self.assertEqual([e["title"] for e in res["events"]], ["Urlaub", "Zahnarzt"])
        self.assertEqual(res["events"][0]["end"], "2027-01-06")
        self.assertEqual((res["status"], res["unreadable_calendars"]), ("PARTIAL", ["Kaputt"]))
        q = parse_qs(urlparse(self.calls[1][1]).query)
        self.assertEqual((q["timeMin"], q["timeMax"]), (["2027-01-05T00:00:00+01:00"], ["2027-01-06T00:00:00+01:00"]))

    def test_nothing_is_written_without_yes(self):
        self.connect()
        self.answers[("GET", "events/e1")] = 200, EVENT
        note = self.home / "n.txt"
        note.write_text("x")
        for argv in (("create", "--title", "T", "--start", "2027-01-05T09:00"),
                     ("update", "--id", "e1", "--title", "Neu"),
                     ("save", "--name", "n.txt", "--file", str(note))):
            self.assertEqual(self.run_cmd(*argv)[1]["status"], "PREVIEW")
        self.assertEqual([c[0] for c in self.calls], ["GET"])

    def test_create_uses_berlin_time_and_whole_days(self):
        self.connect()
        self.answers[("POST", "/events")] = 200, EVENT
        self.run_cmd("create", "--title", "T", "--start", "2027-07-05T09:00", "--yes")
        body = json.loads(self.calls[-1][2])
        self.assertEqual(body["start"]["dateTime"], "2027-07-05T09:00:00+02:00")
        self.assertEqual(body["end"]["dateTime"], "2027-07-05T10:00:00+02:00")
        self.run_cmd("create", "--title", "T", "--start", "2027-01-08", "--end", "2027-01-10", "--yes")
        body = json.loads(self.calls[-1][2])
        self.assertEqual((body["start"], body["end"]), ({"date": "2027-01-08"}, {"date": "2027-01-11"}))
        self.assertEqual(self.run_cmd("create", "--title", "T", "--start", "morgen")[1]["status"], "BAD_DATE")

    def test_move_keeps_length_and_mails_nobody(self):
        self.connect()
        self.answers = {("GET", "events/e1"): (200, EVENT), ("PATCH", "events/e1"): (200, EVENT)}
        self.run_cmd("update", "--id", "e1", "--start", "2027-01-06T11:00", "--yes")
        method, url, body = self.calls[-1]
        self.assertEqual(json.loads(body)["end"]["dateTime"], "2027-01-06T11:30:00+01:00")
        self.assertIn("sendUpdates=none", url)

    def test_drive_find_escapes_and_read_exports_docs(self):
        self.connect()
        self.answers[("GET", "/files?")] = 200, {"files": []}
        self.run_cmd("find", "Jan's", "Vertrag")
        self.assertIn("Jan\\'s Vertrag", parse_qs(urlparse(self.calls[-1][1]).query)["q"][0])
        self.answers = {("GET", "/export?"): (200, "Hallo ä".encode()),
                        ("GET", "/files/d1?"): (200, {"id": "d1", "name": "Doc",
                                                      "mimeType": "application/vnd.google-apps.document"})}
        self.assertEqual(self.run_cmd("read", "d1")[1]["text"], "Hallo ä")

    def test_binary_download_stays_in_its_folder(self):
        self.connect()
        self.answers = {("GET", "alt=media"): (200, b"%PDF"),
                        ("GET", "/files/p?"): (200, {"id": "p", "name": "../../x.pdf", "mimeType": "application/pdf"})}
        path = Path(self.run_cmd("read", "p")[1]["path"])
        self.assertEqual(path.parent, self.home / "google/downloads")
        self.assertEqual(path.read_bytes(), b"%PDF")

    def test_login_files_are_never_uploaded(self):
        self.connect()
        res = self.run_cmd("save", "--name", "t", "--file", str(self.home / "google/token.json"), "--yes")[1]
        self.assertEqual((res["status"], self.calls), ("NOT_ALLOWED", []))


if __name__ == "__main__":
    unittest.main()

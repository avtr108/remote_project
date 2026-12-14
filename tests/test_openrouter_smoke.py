import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import openrouter_smoke as sm  # noqa: E402

KEY = "sk-or-test-SECRET-0123"
TOOL_OK = {"model": "m/served", "usage": {"prompt_tokens": 40, "completion_tokens": 9, "cost": 0.000009},
           "choices": [{"message": {"tool_calls": [{"function": {"name": "get_weather_stub",
                                                                 "arguments": json.dumps({"city": "Freiburg"})}}]}}]}
CHAT_OK = {"model": "m/served", "usage": {"prompt_tokens": 12, "completion_tokens": 2, "cost": 0.000002},
           "choices": [{"message": {"content": "ok"}}]}
KEY_OK = {"data": {"label": "hermes", "limit": 10, "usage": 0.5}}


class Fake:
    """Scripted local server: script maps (method, path) to a list of (status, headers, body) replies."""

    def __init__(self, script):
        self.script, self.seen, self.auth = script, [], []
        owner = self

        class H(BaseHTTPRequestHandler):
            def _serve(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}") if length else {}
                owner.seen.append((self.command, self.path, body))
                owner.auth.append(self.headers.get("Authorization"))
                replies = owner.script.get((self.command, self.path), [])
                status, headers, payload = replies.pop(0) if len(replies) > 1 else (replies[0] if replies else (404, {}, {}))
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(json.dumps(payload).encode())

            do_GET = do_POST = _serve

            def log_message(self, *a):
                pass

        self.srv = HTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}/api/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def ok_script():
    return {("GET", "/api/v1/key"): [(200, {}, KEY_OK)],
            ("POST", "/api/v1/chat/completions"): [(200, {}, CHAT_OK), (200, {}, TOOL_OK)]}


class Smoke(unittest.TestCase):
    def run_against(self, script, model="anthropic/claude-haiku-5.5", retries=2):
        srv = Fake(script)
        self.addCleanup(srv.close)
        sleeps = []
        rep = sm.run(srv.url, KEY, model, retries, 5, sleep=sleeps.append)
        return srv, rep, sleeps

    def test_happy_path_auth_chat_tool_call_and_usage(self):
        srv, rep, _ = self.run_against(ok_script())
        self.assertTrue(rep["ok"])
        self.assertTrue(rep["tool_call"]["tool_call_ok"])
        self.assertEqual(rep["chat"]["cost_usd"], 0.000002)
        self.assertTrue(all(a == f"Bearer {KEY}" for a in srv.auth))
        chat = [b for m, p, b in srv.seen if p.endswith("completions")]
        self.assertEqual(chat[0]["max_tokens"], 16)          # token cap on every paid call
        self.assertEqual(chat[1]["tool_choice"], "required")

    def test_bad_key_stops_without_paid_calls(self):
        srv, rep, _ = self.run_against({("GET", "/api/v1/key"): [(401, {}, {"error": "no"})]})
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["key"]["error"], "auth")
        self.assertFalse(any(p.endswith("completions") for _, p, _ in srv.seen))

    def test_invalid_model_id_is_reported_and_not_retried(self):
        s = ok_script()
        s[("POST", "/api/v1/chat/completions")] = [(400, {}, {"error": {"message": "not a valid model ID"}})]
        srv, rep, sleeps = self.run_against(s, model="anthropic/claude-haiku-9.9")
        self.assertEqual(rep["chat"]["error"], "invalid_model")
        self.assertEqual(sleeps, [])
        self.assertEqual(sum(1 for _, p, _ in srv.seen if p.endswith("completions")), 1)

    def test_out_of_credit_stops(self):
        s = ok_script()
        s[("POST", "/api/v1/chat/completions")] = [(402, {}, {"error": "credits"})]
        _, rep, _ = self.run_against(s)
        self.assertEqual(rep["chat"]["error"], "credit")
        self.assertNotIn("tool_call", rep)

    def test_rate_limit_retries_then_succeeds_within_bound(self):
        s = ok_script()
        s[("POST", "/api/v1/chat/completions")] = [(429, {"Retry-After": "3"}, {}), (200, {}, CHAT_OK), (200, {}, TOOL_OK)]
        _, rep, sleeps = self.run_against(s)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["chat"]["attempts"], 2)
        self.assertEqual(sleeps, [3.0])

    def test_persistent_rate_limit_gives_up_after_max_retries(self):
        s = ok_script()
        s[("POST", "/api/v1/chat/completions")] = [(429, {}, {})]
        srv, rep, sleeps = self.run_against(s, retries=2)
        self.assertEqual(rep["chat"]["error"], "rate_limit")
        self.assertEqual(sum(1 for _, p, _ in srv.seen if p.endswith("completions")), 3)  # 1 try + 2 retries, no loop
        self.assertEqual(len(sleeps), 2)

    def test_upstream_outage_bounded(self):
        s = ok_script()
        s[("POST", "/api/v1/chat/completions")] = [(503, {}, {})]
        _, rep, _ = self.run_against(s, retries=1)
        self.assertEqual(rep["chat"]["error"], "upstream")

    def test_model_without_working_tool_call_fails_the_run(self):
        s = ok_script()
        s[("POST", "/api/v1/chat/completions")] = [(200, {}, CHAT_OK), (200, {}, CHAT_OK)]  # second reply has no tool call
        _, rep, _ = self.run_against(s)
        self.assertFalse(rep["tool_call"]["tool_call_ok"])
        self.assertFalse(rep["ok"])

    def test_model_switching_sends_the_requested_id(self):
        for model in ("anthropic/claude-haiku-5.5", "anthropic/claude-sonnet-5.5"):
            srv, rep, _ = self.run_against(ok_script(), model=model)
            sent = {b["model"] for _, p, b in srv.seen if p.endswith("completions")}
            self.assertEqual(sent, {model})

    def test_timeout_is_retried_then_reported(self):
        srv = Fake({})
        srv.close()  # nothing listening: connection refused -> network error, bounded
        with self.assertRaises(sm.ApiError) as ctx:
            sm.request(srv.url, KEY, "/key", retries=1, timeout=1, sleep=lambda s: None)
        self.assertIn(ctx.exception.kind, ("network", "timeout"))

    def test_key_is_only_sent_to_openrouter_or_localhost(self):
        with self.assertRaises(ValueError):
            sm.request("https://evil.example/api/v1", KEY, "/key")
        self.assertEqual(sm.safe_base("https://openrouter.ai/api/v1/"), "https://openrouter.ai/api/v1")

    def test_cli_dry_run_makes_no_call_and_live_needs_key(self):
        import io, contextlib, os
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = sm.main([])
        self.assertEqual(rc, 0)
        self.assertIn("DRY RUN", buf.getvalue())
        os.environ.pop("OPENROUTER_API_KEY", None)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = sm.main(["--live"])
        self.assertEqual(rc, 2)
        self.assertNotIn(KEY, buf.getvalue())


if __name__ == "__main__":
    unittest.main()

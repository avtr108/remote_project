#!/usr/bin/env python3
"""Stage B smoke test for OpenRouter: auth, model id, plain call, tool call, usage and cost.

Default is a DRY RUN: prints what it would do and makes no network call. `--live` makes real,
paid (tiny, max_tokens capped) calls with OPENROUTER_API_KEY from the environment. The key is
never printed or logged, and is only sent to openrouter.ai or a localhost test server.

    python3 scripts/openrouter_smoke.py                 # dry run
    OPENROUTER_API_KEY=... python3 scripts/openrouter_smoke.py --live --tier default
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import models_config  # noqa: E402

DEFAULT_BASE = "https://openrouter.ai/api/v1"
RETRYABLE = {429, 500, 502, 503, 504}

TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather_stub",
        "description": "Return a weather stub for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


class ApiError(Exception):
    """kind: auth, credit, invalid_model, bad_request, rate_limit, upstream, timeout, network."""

    def __init__(self, kind, status=None, detail=""):
        super().__init__(f"{kind} (HTTP {status}): {detail}" if status else f"{kind}: {detail}")
        self.kind, self.status, self.detail = kind, status, detail


def classify(status, body=""):
    if status in (401, 403):
        return "auth"
    if status == 402:
        return "credit"
    if status == 404:
        return "invalid_model"
    if status == 400:
        return "invalid_model" if "model" in body.lower() else "bad_request"
    if status == 429:
        return "rate_limit"
    if status >= 500:
        return "upstream"
    return "bad_request"


def safe_base(base_url):
    host = urllib.parse.urlparse(base_url).hostname or ""
    if host in ("openrouter.ai", "localhost", "127.0.0.1"):
        return base_url.rstrip("/")
    raise ValueError("refusing to send the API key to a host other than openrouter.ai or localhost")


def request(base_url, key, path, payload=None, *, retries=2, timeout=60, sleep=time.sleep):
    """One API call with bounded retries (429, 5xx, timeout). Returns (json, attempts)."""
    url = safe_base(base_url) + path
    data = json.dumps(payload).encode() if payload is not None else None
    last = None
    for attempt in range(1, retries + 2):
        req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
        req.add_header("Authorization", f"Bearer {key}")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode() or "{}"), attempt
        except urllib.error.HTTPError as exc:
            body = exc.read().decode(errors="replace")[:300]
            last = ApiError(classify(exc.code, body), exc.code, body)
            wait = min(float(exc.headers.get("Retry-After") or 0), 10)
        except TimeoutError:
            last, wait = ApiError("timeout", None, f"no answer in {timeout}s"), 1
        except urllib.error.URLError as exc:
            last = ApiError("timeout" if isinstance(exc.reason, TimeoutError) else "network", None, str(exc.reason))
            wait = 1
        status_ok = last.status in RETRYABLE or last.kind in ("timeout", "network")
        if not status_ok or attempt > retries:
            raise last
        sleep(wait or 2 ** (attempt - 1))
    raise last


def usage_of(resp):
    u = resp.get("usage") or {}
    return {
        "prompt_tokens": u.get("prompt_tokens"),
        "completion_tokens": u.get("completion_tokens"),
        "cost_usd": u.get("cost"),  # present when usage accounting is on; None = not reported
    }


def check_key(base, key, **kw):
    data, _ = request(base, key, "/key", **kw)
    d = data.get("data", data)
    return {"label_present": bool(d.get("label")), "limit": d.get("limit"), "usage": d.get("usage")}


def check_chat(base, key, model, **kw):
    resp, attempts = request(base, key, "/chat/completions", {
        "model": model, "max_tokens": 16, "usage": {"include": True},
        "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
    }, **kw)
    return {"attempts": attempts, "model_served": resp.get("model"), **usage_of(resp)}


def check_tool_call(base, key, model, **kw):
    resp, attempts = request(base, key, "/chat/completions", {
        "model": model, "max_tokens": 64, "usage": {"include": True},
        "tools": [TOOL], "tool_choice": "required",
        "messages": [{"role": "user", "content": "What is the weather in Freiburg? Use the tool."}],
    }, **kw)
    msg = ((resp.get("choices") or [{}])[0]).get("message") or {}
    calls = msg.get("tool_calls") or []
    ok = bool(calls) and calls[0].get("function", {}).get("name") == "get_weather_stub"
    if ok:
        try:
            ok = "city" in json.loads(calls[0]["function"].get("arguments") or "{}")
        except ValueError:
            ok = False
    return {"attempts": attempts, "tool_call_ok": ok, **usage_of(resp)}


def run(base, key, model, retries, timeout, sleep=time.sleep):
    kw = {"retries": retries, "timeout": timeout, "sleep": sleep}
    report = {"model": model}
    for name, fn in (("key", lambda: check_key(base, key, **kw)),
                     ("chat", lambda: check_chat(base, key, model, **kw)),
                     ("tool_call", lambda: check_tool_call(base, key, model, **kw))):
        try:
            report[name] = fn()
        except ApiError as exc:
            report[name] = {"error": exc.kind, "status": exc.status}
            break  # first failure ends the run: no loops, no further paid calls
    report["ok"] = (
        "error" not in report.get("key", {"error": 1})
        and "error" not in report.get("chat", {"error": 1})
        and report.get("tool_call", {}).get("tool_call_ok") is True
    )
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--live", action="store_true", help="make real (paid, tiny) calls")
    ap.add_argument("--tier", default="default", choices=models_config.TIERS)
    ap.add_argument("--model", help="override the model id (a candidate from config/models.yaml)")
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    args = ap.parse_args(argv)

    cfg = models_config.load()
    problems = models_config.validate(cfg)
    if problems:
        print("config/models.yaml invalid:", *problems, sep="\n- ")
        return 2
    model = args.model or models_config.tier_id(cfg, args.tier)
    retries, timeout = cfg["limits"]["max_retries"], cfg["limits"]["timeout_seconds"]
    if not args.live:
        print(f"DRY RUN: would call {args.base_url} with model {model}, retries={retries}, timeout={timeout}s,")
        print("checks: GET /key, chat completion (max_tokens 16), forced tool call (max_tokens 64). Add --live to run.")
        return 0
    key = os.environ.get(cfg["key_env"], "")
    if not key:
        print(f"{cfg['key_env']} is not set; refusing to run.")
        return 2
    report = run(args.base_url, key, model, retries, timeout)
    print(json.dumps(report, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())

"""Live Claude usage: fully offline, fake credentials and fake HTTP only."""
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from rungrelay import claude_usage as cu, console
from rungrelay.__main__ import main
from rungrelay.store import check_config

TOKEN = "test-token-not-a-real-secret"
NOW = 1_800_000_000.0
BODY = {"five_hour": {"utilization": 42.0, "resets_at": "2027-01-15T10:00:00+00:00"},
        "seven_day": {"utilization": 12.5, "resets_at": "2027-01-20T00:00:00Z"},
        "limits": []}


class Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class FakeHTTP:
    """Records requests; replies with queued bodies / HTTP errors."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.requests = []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        if callable(reply):
            reply = reply(req)
        return Resp(json.dumps(reply).encode())


def http_error(code, retry=None):
    headers = {"Retry-After": retry} if retry is not None else {}
    from email.message import Message
    msg = Message()
    for k, v in headers.items():
        msg[k] = v
    return HTTPError(cu.ENDPOINT, code, "error", msg, io.BytesIO(b'{"error":"x"}'))


def creds(token=TOKEN, expires_ms=(NOW + 30 * 86400) * 1000):
    oauth = {"accessToken": token, "refreshToken": "test-refresh-token", "expiresAt": expires_ms}
    return json.dumps({"claudeAiOauth": oauth})


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.profile = self.tmp / "profile"
        self.profile.mkdir()
        self.cache = self.tmp / "usage-cache.json"
        cu._service_hint.clear()

    def write_creds(self, text=None, d=None):
        (d or self.profile).joinpath(".credentials.json").write_text(text or creds())

    def get(self, http, now=NOW, **kw):
        kw.setdefault("platform", "linux")
        return cu.get(str(self.profile), now, cache_file=self.cache, opener=http, **kw)


class Parsing(Base):
    def test_success(self):
        u = cu.parse_usage(BODY)
        self.assertEqual(u["5h"]["used"], 42.0)
        self.assertEqual(u["7d"]["used"], 12.5)
        from datetime import datetime, timezone
        self.assertEqual(u["7d"]["resets_at"], datetime(2027, 1, 20, tzinfo=timezone.utc).timestamp())
        self.assertEqual(u["5h"]["resets_at"],
                         datetime(2027, 1, 15, 10, tzinfo=timezone.utc).timestamp())

    def test_null_windows_and_garbage(self):
        self.assertEqual(cu.parse_usage({"five_hour": None, "seven_day": None}), {})
        u = cu.parse_usage({"five_hour": {"utilization": 130, "resets_at": None},
                            "seven_day": {"utilization": "x"}})
        self.assertEqual(u, {"5h": {"used": 100.0, "resets_at": None}})
        with self.assertRaises(cu.UsageError):
            cu.parse_usage([])

    def test_credentials_parsing(self):
        self.assertEqual(cu.parse_credentials(creds(expires_ms=1_700_000_000_000)),
                         (TOKEN, 1_700_000_000.0))
        self.assertIsNone(cu.parse_credentials("not json"))
        self.assertIsNone(cu.parse_credentials(json.dumps({"claudeAiOauth": {"accessToken": ""}})))
        self.assertEqual(cu.parse_credentials(json.dumps({"claudeAiOauth": {"accessToken": "t"}})),
                         ("t", None))

    def test_retry_after(self):
        self.assertEqual(cu.retry_after("120", NOW), 120)
        self.assertEqual(cu.retry_after(None, NOW), 300)
        self.assertEqual(cu.retry_after("0", NOW), 300)
        self.assertEqual(cu.retry_after("soon", NOW), 300)
        from email.utils import formatdate
        self.assertAlmostEqual(cu.retry_after(formatdate(NOW + 900, usegmt=True), NOW), 900, delta=1)
        self.assertEqual(cu.retry_after("99999999", NOW), cu.MAX_BACKOFF)

    def test_settings(self):
        self.assertEqual(cu.settings({}), (True, 300))
        self.assertEqual(cu.settings({"claude_usage": False, "claude_usage_ttl": 900}), (False, 900))
        self.assertEqual(cu.settings({"claude_usage_ttl": 5}), (True, 300))  # floor
        with patch.dict(os.environ, {"RUNGRELAY_NO_LIVE_USAGE": "1"}):
            self.assertFalse(cu.settings({})[0])
        for bad in ({"claude_usage": "yes"}, {"claude_usage_ttl": "300"}, {"claude_usage_ttl": 0}):
            with self.assertRaises(ValueError):
                check_config(dict(rungs=[], **bad))
        check_config({"rungs": [], "claude_usage": False, "claude_usage_ttl": 600})


class Keychain(Base):
    def test_service_names(self):
        home = self.tmp / "home"
        (home / ".claude").mkdir(parents=True)
        with patch.dict(os.environ, {"HOME": str(home)}):
            self.assertEqual(cu.keychain_services("~/.claude")[0], "Claude Code-credentials")
            custom = cu.keychain_services("~/.claude-accounts/work")
        expanded = str(home / ".claude-accounts/work")
        for spelling in ("~/.claude-accounts/work", expanded):
            want = "Claude Code-credentials-" + hashlib.sha256(spelling.encode()).hexdigest()[:8]
            self.assertIn(want, custom)
        self.assertNotIn("Claude Code-credentials", custom)
        self.assertTrue(all(len(s.rsplit("-", 1)[1]) == 8 for s in custom))

    def test_reads_keychain_read_only(self):
        calls = []
        want = cu.keychain_services(str(self.profile))[-1]

        def runner(argv, **kw):
            calls.append(argv)
            ok = argv[-2] == want
            return type("P", (), {"returncode": 0 if ok else 44, "stdout": creds() if ok else ""})()

        got = cu.read_credentials(str(self.profile), runner, "darwin")
        self.assertEqual(got[0], TOKEN)
        for argv in calls:
            self.assertEqual(argv[:2], ["/usr/bin/security", "find-generic-password"])
            self.assertEqual(argv[-1], "-w")
        # remembered service is tried first next time; nothing ever written
        calls.clear()
        cu.read_credentials(str(self.profile), runner, "darwin")
        self.assertEqual(len(calls), 1)
        self.assertFalse(any("add-generic-password" in a or "delete" in " ".join(a) for a in calls))
        self.assertEqual(list(self.profile.iterdir()), [])

    def test_file_preferred_and_not_modified(self):
        self.write_creds()
        f = self.profile / ".credentials.json"
        before = (f.read_bytes(), f.stat().st_mtime_ns)
        got = cu.read_credentials(str(self.profile), lambda *a, **k: self.fail("keychain"), "darwin")
        self.assertEqual(got[0], TOKEN)
        self.get(FakeHTTP(BODY))
        self.assertEqual((f.read_bytes(), f.stat().st_mtime_ns), before)

    def test_missing_credentials(self):
        http = FakeHTTP(BODY)
        r = self.get(http)
        self.assertIsNone(r["usage"])
        self.assertEqual(r["note"], cu.NOTES["no_credentials"])
        self.assertEqual(http.requests, [])
        none = lambda *a, **k: type("P", (), {"returncode": 44, "stdout": ""})()  # noqa: E731
        self.assertIsNone(cu.read_credentials(str(self.profile), none, "darwin"))


class Fetching(Base):
    def test_success_request_and_cache_ttl(self):
        self.write_creds()
        http = FakeHTTP(BODY)
        r = self.get(http)
        self.assertEqual((r["usage"]["5h"]["used"], r["source"], r["note"]), (42.0, "anthropic", None))
        req = http.requests[0]
        self.assertEqual(req.full_url, "https://api.anthropic.com/api/oauth/usage")
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.unredirected_hdrs["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn("Authorization", req.headers)  # never forwarded on a redirect
        self.assertEqual(req.headers["Anthropic-beta"], "oauth-2025-04-20")
        self.assertTrue(req.headers["User-agent"].startswith("rungrelay/"))
        # cached for the TTL, shared through the cache file
        self.get(http, NOW + 299)
        self.assertEqual(len(http.requests), 1)
        self.get(http, NOW + 301)
        self.assertEqual(len(http.requests), 2)
        self.get(http, NOW + 302, ttl=900)
        self.assertEqual(len(http.requests), 2)

    def test_force_bypasses_ttl_with_floor(self):
        self.write_creds()
        http = FakeHTTP(BODY)
        self.get(http)
        self.get(http, NOW + 5, force=True)
        self.assertEqual(len(http.requests), 1)  # double click ignored
        self.get(http, NOW + 30, force=True)
        self.assertEqual(len(http.requests), 2)

    def test_null_windows_mean_no_subscription(self):
        self.write_creds()
        r = self.get(FakeHTTP({"five_hour": None, "seven_day": None}))
        self.assertIsNone(r["usage"])
        self.assertEqual(r["note"], cu.NOTES["no_subscription"])

    def test_expired_token_never_hits_network(self):
        self.write_creds(creds(expires_ms=(NOW - 10) * 1000))
        http = FakeHTTP(BODY)
        r = self.get(http)
        self.assertIsNone(r["usage"])
        self.assertEqual(r["note"], cu.NOTES["expired"])
        self.assertEqual(http.requests, [])

    def test_401_falls_back_even_with_cache(self):
        self.write_creds()
        self.get(FakeHTTP(BODY))
        http = FakeHTTP(http_error(401))
        r = self.get(http, NOW + 400)
        self.assertIsNone(r["usage"])
        self.assertEqual(r["note"], cu.NOTES["unauthorized"])
        r = self.get(http, NOW + 410)
        self.assertIsNone(r["usage"])
        self.assertEqual(len(http.requests), 1)

    def test_429_backoff_serves_cached(self):
        self.write_creds()
        self.get(FakeHTTP(BODY))
        http = FakeHTTP(http_error(429, "120"))
        t = NOW + 400
        r = self.get(http, t)
        self.assertEqual(r["usage"]["5h"]["used"], 42.0)  # last known value
        self.assertEqual(r["retry_at"], t + 120)
        self.assertEqual(r["note"], cu.NOTES["rate_limited"])
        # no network until retry_at, even for a forced refresh
        self.get(http, t + 60)
        self.get(http, t + 100, force=True)
        self.assertEqual(len(http.requests), 1)
        r = self.get(FakeHTTP(dict(BODY, five_hour={"utilization": 50.0, "resets_at": None})), t + 121)
        self.assertEqual(r["usage"]["5h"]["used"], 50.0)
        self.assertIsNone(r["note"])

    def test_429_without_retry_after_waits_five_minutes(self):
        self.write_creds()
        http = FakeHTTP(http_error(429))
        r = self.get(http)
        self.assertIsNone(r["usage"])
        self.assertEqual(r["retry_at"], NOW + 300)
        self.get(http, NOW + 299)
        self.assertEqual(len(http.requests), 1)

    def test_offline_and_bad_json(self):
        self.write_creds()
        self.get(FakeHTTP(BODY))
        r = self.get(FakeHTTP(OSError("down")), NOW + 400)
        self.assertEqual((r["usage"]["7d"]["used"], r["note"]), (12.5, cu.NOTES["offline"]))
        r = self.get(FakeHTTP(lambda req: "unexpected"), NOW + 500)
        self.assertEqual(r["note"], cu.NOTES["error"])

    def test_passed_reset_starts_fresh(self):
        self.write_creds()
        body = {"five_hour": {"utilization": 100, "resets_at": "2027-01-15T10:00:00+00:00"}}
        self.get(FakeHTTP(body))
        later = cu._ts("2027-01-15T10:00:01+00:00")
        r = cu.get(str(self.profile), later, cache_file=self.cache, platform="linux",
                   opener=FakeHTTP(http_error(429, "60")))
        self.assertEqual(r["usage"]["5h"]["used"], 0.0)

    def test_disabled(self):
        self.write_creds()
        http = FakeHTTP(BODY)
        r = self.get(http, enabled=False)
        self.assertIsNone(r["usage"])
        self.assertEqual(http.requests, [])

    def test_no_token_in_cache_or_results(self):
        self.write_creds()
        replies = (BODY, http_error(401), http_error(429, "5"), OSError(TOKEN), BODY)
        for i, reply in enumerate(replies):
            http = FakeHTTP(reply)
            r = self.get(http, NOW + 1000 * i)
            self.assertEqual(len(http.requests), 1)
            self.assertNotIn(TOKEN, json.dumps(r))
            self.assertNotIn("test-refresh-token", json.dumps(r))
        text = self.cache.read_text()
        self.assertNotIn(TOKEN, text)
        self.assertNotIn("refresh", text.lower())
        try:
            cu.fetch(TOKEN, FakeHTTP(OSError("boom " + TOKEN)), NOW)
        except cu.UsageError as exc:
            self.assertNotIn(TOKEN, str(exc) + repr(exc) + repr(exc.__cause__) + repr(exc.__context__))


class Integration(unittest.TestCase):
    """CLI, console and balanced routing with two fake Claude rungs."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        p = patch.dict(os.environ, {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home),
                                    "XDG_STATE_HOME": str(self.home)}, clear=True)
        p.start()
        self.addCleanup(p.stop)
        self.config = self.home / "rungrelay/config.json"
        self.config.parent.mkdir(parents=True)
        rungs = []
        for name, token in (("claude-a", "test-token-a"), ("claude-b", "test-token-b")):
            d = self.home / name
            d.mkdir()
            (d / ".credentials.json").write_text(creds(token, 4_000_000_000_000))
            rungs.append(dict(name=name, type="claude-cli", dir=str(d), badge=name[-1]))
        self.data = {"mode": "balanced", "rungs": rungs}
        self.config.write_text(json.dumps(self.data))
        used = {"test-token-a": 80.0, "test-token-b": 10.0}
        self.http = FakeHTTP(lambda req: {
            "five_hour": {"utilization": used[req.unredirected_hdrs["Authorization"][7:]],
                          "resets_at": "2099-01-01T00:00:00Z"},
            "seven_day": {"utilization": 5.0, "resets_at": "2099-01-05T00:00:00Z"}})
        p = patch.object(cu, "OPENER", self.http)
        p.start()
        self.addCleanup(p.stop)
        p = patch("shutil.which", return_value="/bin/fake")
        p.start()
        self.addCleanup(p.stop)
        cu._service_hint.clear()

    def call(self, *args):
        with patch("sys.stdout", io.StringIO()) as out, patch("sys.stderr", io.StringIO()) as err:
            code = main(["--config", str(self.config), *args])
        self.assertEqual(code, 0, err.getvalue())
        return out.getvalue() + err.getvalue()

    def test_status_balanced_prefers_real_remaining(self):
        st = json.loads(self.call("status", "--json"))
        self.assertEqual(st["active"], "claude-b")  # 90% left beats 20% left
        a = st["rungs"][0]
        self.assertEqual((a["usage"]["5h"]["remaining"], a["usage"]["7d"]["remaining"]), (20.0, 95.0))
        self.assertEqual(a["usage_source"], "anthropic")
        self.assertTrue(a["usage"]["5h"]["resets_at"].startswith("20"))
        human = self.call("status")
        self.assertIn("5h 90% left", human)
        self.assertIn("Active: claude-b (balanced)", human)
        self.assertEqual(len(self.http.requests), 2)  # second status served from cache
        cache = (self.home / "rungrelay/usage-cache.json").read_text()
        for out in (json.dumps(st), human, cache):
            self.assertNotIn("test-token", out)
        self.assertEqual(json.loads(self.call("status", "--json", "--mode", "priority"))["active"],
                         "claude-a")

    def test_disabled_falls_back_to_local_counts(self):
        self.config.write_text(json.dumps(dict(self.data, claude_usage=False)))
        human = self.call("status")
        self.assertIn("usage unavailable, 0 local calls in 5h", human)
        self.assertIn("disabled", human)
        self.assertEqual(self.http.requests, [])

    def test_rate_limited_status_shows_note_without_secret(self):
        self.http.replies = [http_error(429, "600")]
        st = json.loads(self.call("status", "--json"))
        self.assertIsNone(st["rungs"][0]["usage"])
        self.assertIn("rate-limited", st["rungs"][0]["usage_note"])
        self.assertIn("usage_retry_at", st["rungs"][0])
        self.assertEqual(st["active"], "claude-a")  # no data -> fewest calls, priority order
        self.assertNotIn("test-token", json.dumps(st))

    def test_console_refresh_and_status(self):
        server, token = console.make_server(self.config, port=0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with urlopen(url + "/api/status", timeout=10) as res:
            st = json.loads(res.read())
        self.assertEqual(st["active"], "claude-b")
        b = st["rungs"][1]
        self.assertEqual((b["remaining"], b["usage_source"]), (90.0, "anthropic usage api"))
        self.assertEqual(st["tray_text"], "20a  90b")
        self.assertNotIn("test-token", json.dumps(st))
        self.assertEqual(len(self.http.requests), 2)
        with urlopen(url + "/api/status", timeout=10):
            pass
        self.assertEqual(len(self.http.requests), 2)  # within TTL
        # bypass TTL once the double-click floor has passed
        with patch.object(cu.time, "time", return_value=__import__("time").time() + 20):
            req = Request(url + "/api/refresh", b"{}", {"Content-Type": "application/json",
                                                        "X-RungRelay-Token": token})
            with urlopen(req, timeout=10) as res:
                self.assertEqual(json.loads(res.read())["active"], "claude-b")
        self.assertEqual(len(self.http.requests), 4)

    def test_demo_refresh_stays_offline(self):
        demo = console.DemoBackend()
        with patch.object(cu, "OPENER", lambda *a, **k: self.fail("network in demo")), \
                patch.object(cu, "RUNNER", lambda *a, **k: self.fail("keychain in demo")):
            st = demo.refresh()
        self.assertTrue(st["demo"])
        self.assertEqual(st["rungs"][0]["usage_source"], "simulated")


if __name__ == "__main__":
    unittest.main()

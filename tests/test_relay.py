import io
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from rungrelay.__main__ import main
from rungrelay.limits import LIMIT, deadline


class Limits(unittest.TestCase):
    now = 1767268800  # 2026-01-01 noon UTC

    def test_detection(self):
        for message in ("rate_limit_exceeded", "usage limit reached", "quota exhausted",
                        "insufficient_quota", "429", "You've hit your weekly limit"):
            self.assertRegex(message, LIMIT)
        self.assertNotRegex("connection refused", LIMIT)

    def test_relative(self):
        self.assertEqual(deadline("in 2h 5m", self.now), self.now + 7500)
        self.assertEqual(deadline("try again in 30 minutes", self.now), self.now + 1800)
        self.assertEqual(deadline("in 3 minutes", self.now), self.now + 180)

    def test_absolute(self):
        for msg in ("reset_at: 1767279600", "2026-01-01T15:00:00Z",
                    "resets 3pm UTC", "resets at 15:00 (UTC)",
                    "resets Jan 1, 2026 at 3pm UTC", "resets 11pm Asia/Singapore"):
            self.assertEqual(deadline(msg, self.now), self.now + 10800, msg)

    def test_weekly(self):
        self.assertEqual(deadline("weekly limit resets Monday 3pm UTC", self.now),
                         self.now + 4 * 86400 + 10800)

    def test_local(self):
        now = datetime(2026, 1, 1, 16).timestamp()
        for msg in ("resets 3pm", "resets at 15:00"):
            self.assertEqual(deadline(msg, now), datetime(2026, 1, 2, 15).timestamp())
        self.assertEqual(deadline("2026-02-03", now), datetime(2026, 2, 3).timestamp())

    def test_defaults(self):
        for msg, delay in [("weekly limit", 21600), ("bad", 1800), ("in 5s", 5)]:
            self.assertEqual(deadline(msg, self.now), self.now + delay)
        self.assertEqual(deadline("", self.now, "90"), self.now + 90)


def response(data):
    return io.BytesIO(json.dumps(data).encode())


class Relay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.mock(patch.dict(os.environ, {"HOME": str(self.home),
                  "XDG_CONFIG_HOME": str(self.home), "XDG_STATE_HOME": str(self.home),
                  "RUNGRELAY_API_KEY": "dummy-value"}, clear=True))
        self.mock(patch("shutil.which", return_value="fake"))
        self.cli = self.mock(patch("subprocess.run"))
        self.http = self.mock(patch("rungrelay.providers.open_url"))
        self.call("init")
        self.config = self.home / "rungrelay/config.json"
        self.state = self.config.with_name("state.json")
        self.data = json.loads(self.config.read_text())
        for r in self.data["rungs"][:4]:
            Path(r["dir"]).expanduser().mkdir(parents=True)

    def mock(self, p):
        self.addCleanup(p.stop)
        return p.start()

    def call(self, *args, code=0):
        with patch("sys.stdout", io.StringIO()) as out, patch("sys.stderr", io.StringIO()) as err:
            with patch("sys.stdin", io.StringIO("hello")):
                result = main(args)
        self.assertEqual(result, code, err.getvalue())
        self.errors = err.getvalue()
        return out.getvalue()

    def test_init(self):
        self.call("init", code=2)
        self.call("init", "--force")
        self.call("--config", str(self.home / "other"), "init")

    def test_raw_key(self):
        self.data["rungs"][4]["api_key"] = "private-example"
        self.config.write_text(json.dumps(self.data))
        self.call("status", code=2)
        self.assertIn("api_key", self.errors)
        self.assertNotIn("private-example", self.errors)

    def test_status(self):
        self.data["rungs"][0]["enabled"] = False
        self.data["rungs"][1]["dir"] = ""
        self.config.write_text(json.dumps(self.data))
        status = json.loads(self.call("status", "--json"))
        self.assertEqual(status["active"], "codex-primary")
        self.assertEqual([r["status"] for r in status["rungs"][:2]], ["disabled", "unconfigured"])

    def test_dry_run(self):
        self.assertIn("claude-primary", self.call("run", "--dry-run"))
        self.cli.assert_not_called()
        self.http.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_doctor(self):
        self.http.return_value = response({"models": []})
        out = self.call("doctor")
        self.assertIn("RUNGRELAY_API_KEY set", out)
        self.assertNotIn("dummy-value", out)
        self.assertIn("reachable ok", out)

    def test_chain_and_recovery(self):
        self.cli.side_effect = [
            subprocess.CompletedProcess([], 1, "", "usage limit resets in 2m"),
            subprocess.CompletedProcess([], 0, "You've hit your weekly limit", ""),
            subprocess.CompletedProcess([], 173, "", ""),
            subprocess.CompletedProcess([], 1, "quota exceeded", ""),
            subprocess.CompletedProcess([], 0, "first again", "")]
        self.http.side_effect = [
            HTTPError("fake", 429, "", {"Retry-After": "90"}, response({})),
            response({"message": {"content": "local"}})]
        with patch("time.time", return_value=1000) as clock:
            self.assertEqual(json.loads(self.call("run", "--json")),
                             {"rung": "local-ollama", "answer": "local"})
            self.assertIn("Answered by local-ollama", self.errors)
            for call, r in zip(self.cli.call_args_list, self.data["rungs"]):
                key = "CODEX_HOME" if r["type"] == "codex-cli" else "CLAUDE_CONFIG_DIR"
                self.assertEqual(call.kwargs["env"][key], str(Path(r["dir"]).expanduser()))
                self.assertEqual(call.kwargs["input"], "hello")
            self.assertEqual([c.args[0].full_url.split("/")[-1] for c in self.http.call_args_list],
                             ["completions", "chat"])
            self.assertEqual(json.loads(self.state.read_text())["api-fallback"]["limited_until"], 1090)
            self.assertEqual(json.loads(self.call("status", "--json"))["active"], "local-ollama")
            clock.return_value = 1120
            self.assertEqual(self.call("run", "--prompt", "again").strip(), "first again")
            self.assertEqual(self.cli.call_count, 5)

    def test_api(self):
        with patch("shutil.which", return_value=None):
            self.http.return_value = response({"choices": [{"message": {"content": "ok"}}]})
            self.assertEqual(self.call("run").strip(), "ok")
            self.assertIn("api-fallback", self.errors)

    def test_failure_and_clear(self):
        self.cli.side_effect = FileNotFoundError
        self.http.side_effect = OSError
        self.call("run", code=1)
        self.assertIn("No rung succeeded", self.errors)
        self.assertIsNone(json.loads(self.call("status", "--json"))["active"])
        self.call("clear", "claude-primary")
        self.assertEqual(json.loads(self.call("status", "--json"))["active"], "claude-primary")
        self.call("clear")
        self.assertEqual(json.loads(self.state.read_text()), {})

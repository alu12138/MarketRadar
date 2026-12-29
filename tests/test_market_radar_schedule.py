import base64
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from datetime import datetime, timezone

from trendradar import radar
from trendradar.market_heat import HOUR, empty_state, evaluate, run_heat_monitor
from trendradar.notification.splitter import split_content_into_batches

T = 1798549158
N = "中国光刻机"


def tick(state, t, titles=(), complete=True):
    stats = [{"word": N, "titles": [
        {"source_name": str(i % 3), "title": title} for i, title in enumerate(titles)]}]
    return evaluate(state, stats, [], [N], t, complete)


def spike(tag):
    return [f"光刻机{tag}新闻{i}" for i in range(25)]


class Recovery(unittest.TestCase):
    def test_observed_schedule_then_hourly(self):
        s = empty_state()
        for t in (1798422624, 1798452804, 1798491605, 1798516608, T):
            s, result, _ = tick(s, t, spike(str(t)) + ["光刻机出口管制法案通过"])
            self.assertFalse(result[0])
        self.assertEqual(sum(r["valid"] for r in s["samples"]), 0)
        for i in range(1, 7):
            s, result, _ = tick(s, T + i*HOUR, spike("预热") if i == 6 else [])
            self.assertFalse(result[1])
        s, result, _ = tick(s, T + 7*HOUR, spike("突增"))
        self.assertEqual(result[1][N]["level"], 3)

    def test_gap_and_duplicate_after_recovery(self):
        s, _, _ = tick(empty_state(), T)
        s, result, _ = tick(s, T + 8*HOUR, spike("积压"))
        self.assertFalse(result[1])
        s, _, _ = tick(s, T + 9*HOUR, spike("积压"))
        self.assertEqual(s["samples"][-1]["counts"][N], 0)

    def test_boundaries_and_failed_coverage(self):
        for dt, valid in [(1799, None), (1800, True), (9000, True), (9001, False)]:
            s, _, _ = tick(empty_state(), T)
            s, _, _ = tick(s, T + dt)
            self.assertEqual(s["samples"][-1]["valid"] if s["last"] != T else None, valid)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "heat.json"
            with patch.dict(os.environ, MARKET_RADAR_HEAT_STATE=str(p)):
                run_heat_monitor([], [], [N], 2, 11, 4, 9)
                self.assertFalse(p.exists())
                run_heat_monitor([], [], [N], 2, 11, 3, 9)
                self.assertTrue(p.exists())

    def test_feishu_render(self):
        item = dict(title="光刻机进展", source_name="热榜", url="", mobile_url="",
                    ranks=[1], rank_threshold=10, time_display="", count=1)
        data = dict(stats=[dict(word=N, titles=[item], count=1)], new_titles=[],
                    failed_ids=[], total_new_count=0, rss_source_total=9)
        rss = [dict(word=N, count=3, titles=[item, dict(item, title="English only - 中文媒体"),
                                             dict(item, title="光刻机发布 - 中文媒体")])]
        out = "".join(split_content_into_batches(data, "feishu", rss_items=rss))
        self.assertEqual(out.count("光刻机进展"), 1)
        self.assertIn("光刻机发布", out)
        self.assertNotIn("English only", out)
        self.assertNotIn("RSS", out)
        self.assertNotIn("订阅列表", out)


class Scheduler(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.path = Path(self.d.name) / "heat.json"
        self.state = tick(empty_state(), T)[0]
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as z:
            z.writestr("heat.json", json.dumps(self.state))
        self.data = stream.getvalue()
        self.art = dict(id=123, expired=False, name=radar.ART,
                        created_at=datetime.fromtimestamp(T, timezone.utc).isoformat(),
                        digest="sha256:" + hashlib.sha256(self.data).hexdigest(),
                        workflow_run=dict(id=76, head_branch="master", head_repository_id=1482926630))

    def test_restore_reject_corrupt_and_preserve_existing(self):
        with patch.object(radar, "gh", return_value=self.data):
            self.assertRaises(RuntimeError, radar.restore, self.path, dict(self.art, digest="bad"))
            self.assertFalse(self.path.exists())
            self.assertEqual(radar.restore(self.path, self.art), self.state)
            self.assertRaises(FileExistsError, radar.restore, self.path, self.art)
            self.assertRaises(RuntimeError, radar.verify, self.path, T)

    def test_gate_before_send(self):
        output = self.path.with_name("output")
        with (patch.object(radar, "gh", return_value=self.data),
              patch.object(radar, "api", return_value={"artifacts": [self.art]}),
              patch.object(radar, "CLOUD", self.path),
              patch.dict(os.environ, GITHUB_OUTPUT=str(output), GITHUB_STEP_SUMMARY=os.devnull)):
            with patch("time.time", return_value=T+2999):
                radar.ready()
                self.assertFalse(output.exists())
            self.path.unlink()
            with patch("time.time", return_value=T+3000):
                radar.ready()
                self.assertIn("due=true", output.read_text())
            self.assertRaises(RuntimeError, radar.due, T+1, T)

    def test_clock_does_not_duplicate(self):
        for age, running, calls in [(900, False, 0), (3600, True, 0), (3600, False, 1)]:
            with (patch.object(radar, "api", side_effect=[{"state": "active"},
                  {"content": base64.b64encode(b"python3 trendradar/radar.py ready")}]),
                  patch.object(radar, "latest", return_value=self.art),
                  patch.object(radar, "idle", return_value=not running),
                  patch("time.time", return_value=T+age),
                  patch.object(radar, "gh") as send):
                radar.clock()
                self.assertEqual(send.call_count, calls)

    def test_plist(self):
        cfg = plistlib.loads(plistlib.dumps(radar.plist("clock")))
        self.assertEqual(cfg["ProgramArguments"][-1], "clock")
        self.assertTrue(Path(cfg["ProgramArguments"][0]).is_absolute())
        self.assertEqual(len(cfg["StartCalendarInterval"]), 4)
        self.assertNotIn("WEBHOOK", str(cfg))

    def test_local_runs_once_and_retains_history(self):
        self.path.write_text(json.dumps(self.state))
        self.path.with_name("webhook").write_text("https://example.org/hook/secret")
        def run(*args, **kwargs):
            self.assertEqual(kwargs["env"]["MARKET_RADAR_HEAT_STATE"], str(self.path))
            state, _, _ = tick(radar.load(self.path), T + HOUR, ["光刻机新消息"])
            self.path.write_text(json.dumps(state))
            return radar.subprocess.CompletedProcess(args, 0, stdout="")
        with (patch.object(radar, "HOME", self.path.parent),
              patch.object(radar.subprocess, "run", side_effect=run) as crawl,
              patch("time.time", return_value=T+HOUR),
              patch.dict(os.environ, GITHUB_STEP_SUMMARY=os.devnull)):
            radar.local()
            radar.local()
            self.assertEqual(crawl.call_count, 1)
            self.assertEqual(radar.load(self.path.with_name("heat.previous.json")), self.state)
            self.assertEqual(len(radar.load(self.path)["samples"]), 2)

    def test_expired_or_missing_artifact_does_not_reset(self):
        with (patch.object(radar, "api", return_value={"artifacts": [
                dict(self.art, expired=True), dict(self.art, workflow_run=dict(head_branch="other"))]}),
              patch.dict(os.environ, ALLOW_NEW_BASELINE="false")):
            self.assertIsNone(radar.latest())
            self.assertRaises(RuntimeError, radar.ready)

    def test_failed_alert_keeps_samples_but_not_cooldown(self):
        s = self.state
        for i in range(1,7):
            s, _, _ = tick(s, T+i*HOUR)
        self.path.write_text(json.dumps(s))
        stats = [{"word": N, "titles": [{"title": t} for t in spike("新")]}]
        with (patch.dict(os.environ, MARKET_RADAR_HEAT_STATE=str(self.path), GITHUB_STEP_SUMMARY=os.devnull),
              patch("trendradar.market_heat.send", return_value=False) as send,
              patch("time.time", return_value=T+7*HOUR),
              patch("trendradar.market_heat.datetime", wraps=datetime) as mock_dt):
            mock_dt.now.return_value = datetime.fromtimestamp(T+7*HOUR, timezone.utc)
            run_heat_monitor(stats, [], [N], 0, 11, 0, 9)
            send.assert_called_once()
            self.assertFalse(radar.load(self.path)["alerts"])
            self.assertEqual(radar.load(self.path)["last"], T+7*HOUR)
            self.assertRaises(RuntimeError, radar.verify, self.path, T+6*HOUR)

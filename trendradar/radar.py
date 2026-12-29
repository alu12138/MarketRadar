"""MarketRadar scheduling, single writer per deployment. Python 3.9+, stdlib."""
import base64
import fcntl
import getpass
import hashlib
import io
import json
import os
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import datetime, timedelta, timezone

ROOT = Path(__file__).resolve().parents[1]
HOME = Path.home() / "Library/Application Support/MarketRadar"
LABEL = "com.alu12138.marketradar"
PLIST = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
REPO = "alu12138/MarketRadar"
WORKFLOW = "crawler.yml"
CST = timezone(timedelta(hours=8))
MIN_AGE = 50 * 60  # throttle BEFORE crawling / sending, independent of heat thresholds
ART = "market-radar-heat-state"
CLOUD = ROOT / "market-radar-state/heat.json"


def log(msg):
    print(datetime.now(CST).strftime("%F %T"), msg, flush=True)


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def gh(*args):
    return subprocess.check_output(["gh", *args], timeout=90)


def api(path):
    return json.loads(gh("api", f"repos/{REPO}/{path}"))


def latest():
    artifacts = api(f"actions/artifacts?name={ART}&per_page=100")["artifacts"]
    matches = [a for a in artifacts if a["name"] == ART and not a["expired"]
               and (a.get("workflow_run") or {}).get("head_branch") == "master"
               and a["workflow_run"].get("head_repository_id") == 1482926630]
    return max(matches, key=lambda a: (a["created_at"], a["id"]), default=None)


def validate(s):
    require(s["version"] == 1 and type(s["last"]) is int and s["last"] > 0
            and s["last"] == s["samples"][-1]["time"]
            and isinstance(s["seen"], dict) and isinstance(s["alerts"], dict)
            and isinstance(s["daily"], str), "状态格式异常，停止以保护历史")
    prev = 0
    for row in s["samples"]:
        require(prev < row["time"] and isinstance(row["counts"], dict)
                and isinstance(row["rates"], dict) and type(row["valid"]) is bool
                and (not row["valid"] or 1800 <= row["seconds"] <= 9000),
                "历史样本异常，停止以保护历史")
        prev = row["time"]
    return s


def load(path):
    return validate(json.loads(path.read_bytes()))


def restore(path, artifact):
    require(artifact, "找不到可用的热度历史。请检查保留期或从备份恢复")
    raw = gh("api", f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip")
    if artifact.get("digest"):
        require("sha256:" + hashlib.sha256(raw).hexdigest() == artifact["digest"],
                "历史归档校验失败")
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        require(z.getinfo("heat.json").file_size < 32 * 1024 * 1024, "状态过大")
        data = z.read("heat.json")
    state = validate(json.loads(data))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("xb") as f:
        f.write(data)
    log(f"已恢复任务 {artifact['workflow_run']['id']}，历史 {len(state['samples'])} 条")
    return state


def due(last, now):
    require(last <= now, "时钟倒退，请校准系统时间")
    return now - last >= MIN_AGE


def report(state, now):
    rows = [s for s in state["samples"] if now - 86400 <= s["time"] <= now and s["valid"]]
    counts = {name: sum(name in r["rates"] for r in rows)
              for name in state["samples"][-1]["counts"]}
    gap = now - state["last"]
    msg = (f"距上次统计 {gap // 60} 分钟，24h 有效样本 {len(rows)}，"
           f"各组最少 {min(counts.values(), default=0)}/6，最近样本 "
           + ("有效" if state["samples"][-1]["valid"] else "仅基线"))
    log(msg)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            print(msg, file=f)
    return msg


def ready():
    a = latest()
    now = int(time.time())
    if a is None and os.getenv("ALLOW_NEW_BASELINE") == "true":
        require(os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch", "仅允许手工重建")
        CLOUD.parent.mkdir(exist_ok=True)
        log("手工确认无存档，首次采集只建基线")
        last = 0
    else:
        s = restore(CLOUD, a)
        report(s, now)
        last = s["last"]
    # Upload time also throttles attempts with insufficient source coverage.
    gate = max(last, artifact_time(a) if a else 0)
    if not due(gate, now):
        log("距离上次采集不足 50 分钟，本次不采集、不推送、不上传")
        return
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        print("due=true", file=f)
        print(f"last={last}", file=f)


def artifact_time(a):
    return int(datetime.fromisoformat(a["created_at"].replace("Z", "+00:00")).timestamp())


def idle():
    runs = api(f"actions/workflows/{WORKFLOW}/runs?branch=master&per_page=20")
    return all(r["status"] == "completed" for r in runs["workflow_runs"])


def clock(check=False):
    require(api(f"actions/workflows/{WORKFLOW}")["state"] == "active", "云端采集未启用")
    contents = api(f"contents/.github/workflows/{WORKFLOW}?ref=master")
    require(b"python3 trendradar/radar.py ready" in base64.b64decode(contents["content"]),
            "请先将配套工作流及代码合入 master，避免重复推送")
    a = latest()
    require(a, "没有有效云端存档，请检查 Actions")
    now = int(time.time())
    log(f"最新云端归档距今 {(now-artifact_time(a))//60} 分钟")
    if check:
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            report(restore(Path(d) / "heat.json", a), now)
    elif due(artifact_time(a), now) and idle():
        gh("workflow", "run", WORKFLOW, "--ref", "master", "-R", REPO, "-f", "new_baseline=false")
        log("已请求 GitHub 采集，结果以 Actions 日志为准")


def verify(path, last):
    s = load(path)
    report(s, int(time.time()))
    require(s["last"] > last, "热度状态没有推进，请检查来源覆盖率、网络或采集日志")
    if last and not s["samples"][-1]["valid"]:
        log(f"断档 {(s['last']-last)//60} 分钟，积压新闻不参与突增判断")
        if os.getenv("GITHUB_ACTIONS") == "true":
            print("::warning::采集断档，本轮只更新基线")
    if s.get("heat_delivery_failed"):
        raise RuntimeError("飞书热度通知失败，请检查机器人状态")


def local():
    path = HOME / "heat.json"
    before = load(path)
    now = int(time.time())
    report(before, now)
    attempt = HOME / "attempt"
    if not due(max(before["last"], int(attempt.read_text()) if attempt.exists() else 0), now):
        return
    env = dict(os.environ, MARKET_RADAR_HEAT_STATE=str(path), GITHUB_ACTIONS="true",
               FEISHU_WEBHOOK_URL=(HOME / "webhook").read_text().strip(), PYTHONUNBUFFERED="1")
    require(env["FEISHU_WEBHOOK_URL"], "缺少飞书 Webhook")
    shutil.copy2(path, HOME / "heat.previous.json")
    attempt.write_text(str(now))
    # The upstream CLI catches some failures. Verify state advancement independently.
    job = subprocess.run([str(ROOT / ".venv/bin/python"), "-m", "trendradar"],
                         cwd=ROOT, env=env, timeout=720, text=True,
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for line in job.stdout.splitlines():
        if line.startswith(("[热度]", "[RSS] 抓取完成", "飞书所有", "飞书第", "❌")):
            line = line.replace(env["FEISHU_WEBHOOK_URL"].split("/")[-1], "[已隐藏]")
            log(re.sub(r"https?://\S+|/[^ ]*hook/\S+", "[已隐藏]", line))
    verify(path, before["last"])
    require(job.returncode == 0, "采集进程异常退出")


def plist(mode):
    return {"Label": LABEL, "RunAtLoad": True,
            "ProgramArguments": [sys.executable, str(Path(__file__).resolve()), mode],
            "WorkingDirectory": str(ROOT),
            "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin",
                                     "GH_PROMPT_DISABLED": "1"},
            "StartCalendarInterval": [{"Minute": m} for m in (8, 23, 38, 53)],
            "StandardOutPath": str(HOME / "agent.log"),
            "StandardErrorPath": str(HOME / "agent.log")}


def install(mode):
    require(sys.platform == "darwin", "请在登录的 Mac 用户终端执行")
    require(mode in ("clock", "local") and not PLIST.exists(), "请先 stop 旧任务")
    require(shutil.which("gh", path=plist(mode)["EnvironmentVariables"]["PATH"]),
            "请通过 Homebrew 安装 gh")
    if mode == "clock":
        clock(check=True)
    else:
        require((ROOT / ".venv/bin/python").is_file(), "请先运行 uv sync --frozen --no-dev")
        require(api(f"actions/workflows/{WORKFLOW}")["state"] == "disabled_manually" and idle(),
                "请先停用 crawler.yml 并等待已在运行的任务结束")
        a = latest()
        path = HOME / "heat.json"
        if not path.exists():
            restore(path, a)
        else:
            old = load(path)
            if a:
                temp = HOME / f"check-{time.time_ns()}.json"
                remote = restore(temp, a)
                if remote["last"] > old["last"]:
                    path.replace(HOME / f"local-{time.time_ns()}.json")
                    temp.replace(path)
                else:
                    temp.unlink()
        key = HOME / "webhook"
        if not key.exists():
            url = getpass.getpass("输入飞书机器人 Webhook（不回显） ").strip()
            require(re.fullmatch(r"https://(?:open\.feishu\.cn|open\.larksuite\.com)/open-apis/bot/v2/hook/[\w-]+", url),
                    "请检查机器人地址")
            key.write_text(url)
            key.chmod(0o600)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    with PLIST.open("xb") as f:
        plistlib.dump(plist(mode), f)
    try:
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(PLIST)], check=True)
    except Exception:
        PLIST.unlink()
        raise
    log(f"已安装 {mode}，日志在 {HOME}/agent.log")


def main(args):
    os.umask(0o077)
    cmd = args[0]
    if cmd == "ready":
        return ready()
    if cmd == "verify":
        return verify(CLOUD, int(args[1]))
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (HOME / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX if cmd in ("clock", "local") else fcntl.LOCK_EX | fcntl.LOCK_NB)
        if cmd == "install":
            install(args[1])
        elif cmd == "stop":
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{LABEL}"], check=True)
            PLIST.unlink()
            log("已停止，保留历史与配置")
        elif cmd == "status":
            report(load(HOME / "heat.json"), int(time.time()))
        elif cmd == "check":
            clock(check=True)
        elif cmd in ("clock", "local"):
            conf = plistlib.loads(PLIST.read_bytes())
            require(conf["ProgramArguments"][-1] == cmd, "模式不匹配")
            if cmd == "clock":
                clock()
            else:
                local()
        else:
            raise RuntimeError("用法：check | status | install clock | install local | stop")


if __name__ == "__main__":
    try:
        main(sys.argv[1:] or ["help"])
    except Exception as e:
        log(f"执行失败 {type(e).__name__}：{e}" if isinstance(e, RuntimeError) else f"执行失败 {type(e).__name__}")
        sys.exit(1)

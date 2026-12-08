"""常驻浏览器会话：一个浏览器开着不关，登录一次，首页标签常驻，窗口最小化不抢屏幕。

一次测试环境验证中，AI 每跑一个探针脚本就新开一个浏览器：反复抢屏幕、丢登录、重新登录，用户提醒了三次。
用这个工具后，探针脚本（common.probe.open_page）自动连到常驻浏览器，开一个新标签操作，用完只关标签。

    python tools/browser_session.py start --env test --role agent     # 启动并登录，窗口最小化
    python tools/browser_session.py status                             # 查看在运行的会话
    python tools/browser_session.py show --env test --role agent      # 把窗口恢复出来（想看操作时）
    python tools/browser_session.py hide --env test --role agent      # 再最小化
    python tools/browser_session.py stop --env test --role agent      # 关闭（不加参数关闭全部）

- 窗口模式：默认 minimized（有窗口但最小化，任务栏可点开看）；--mode normal 正常窗口；--mode headless 无窗口
- 登录状态存在 .runtime/browser-session/<环境>_<角色>/（浏览器自己的用户目录），关掉再开也不用重新登录
- 只给探针和人工查看用；pytest 用例用 page_as / flow_page_as，不连这个浏览器
"""
import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SESSIONS_FILE = ROOT / ".runtime" / "browser_sessions.json"
PROFILE_DIR = ROOT / ".runtime" / "browser-session"
BASE_PORT = 9333


def _console_utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def load_sessions():
    try:
        return json.loads(SESSIONS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_sessions(data):
    SESSIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SESSIONS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


_LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))   # 本机端口不走公司代理


def alive(port):
    try:
        with _LOCAL.open(f"http://127.0.0.1:{port}/json/version", timeout=2):
            return True
    except Exception:  # noqa: BLE001
        return False


def get_session(env_name, role):
    """在运行的会话 {port, ...}；没有或已关闭返回 None。common.probe 用它判断能否复用。"""
    s = load_sessions().get(f"{env_name}_{role}")
    return s if s and alive(s["port"]) else None


def _free_port():
    used = {s.get("port") for s in load_sessions().values()}
    port = BASE_PORT
    while True:
        if port not in used:
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", port)) != 0:
                    return port
        port += 1


def _executable(p):
    from common import browser as bc
    choice = bc.load_choice() or bc.choose(p.chromium.executable_path)
    if choice.get("channel") == "chrome":
        return bc.find_chrome()
    if choice.get("channel") == "msedge":
        return bc.find_edge()
    return p.chromium.executable_path


def _spawn(args):
    """启动浏览器进程，返回 pid。
    Windows 上由 PowerShell 的 Start-Process 启动：一台公司电脑上，从 Python 子进程直接启动 Chrome 会立即退出
    （退出码 0x80000003，各种 creationflags 都一样），用 PowerShell 启动就正常，而且浏览器不随 Python 退出。"""
    if os.name == "nt":
        def q(s):
            return "'" + str(s).replace("'", "''") + "'"
        cmd = (f"$p = Start-Process -FilePath {q(args[0])} -ArgumentList @({', '.join(q(a) for a in args[1:])}) -PassThru; "
               "Write-Output $p.Id")
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd],
                           capture_output=True, text=True, timeout=60)
        try:
            return int((r.stdout or "").strip().splitlines()[-1])
        except (ValueError, IndexError):
            print(f"PowerShell 启动浏览器失败：{(r.stderr or r.stdout or '').strip()[:300]}")
            return None
    proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return proc.pid


def _kill(pid):
    if not pid:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30)
        else:
            os.kill(pid, 9)
    except Exception:  # noqa: BLE001
        pass


def set_window(page, state):
    """用浏览器协议改窗口状态：minimized / normal。--start-minimized 常被忽略，这个办法可靠。"""
    try:
        cdp = page.context.new_cdp_session(page)
        win = cdp.send("Browser.getWindowForTarget")
        cdp.send("Browser.setWindowBounds", {"windowId": win["windowId"], "bounds": {"windowState": state}})
        return True
    except Exception:  # noqa: BLE001  无窗口模式下没有窗口可改
        return False


UNAVAILABLE = "常驻浏览器在这台电脑上起不来（远程调试端口不通，常见原因是安全软件拦截）。不影响工作：" \
              "探针（common.probe）和造数会自动改用临时浏览器 + 登录缓存，直接继续，不要排查浏览器。"


def _unavailable_mark():
    return PROFILE_DIR / "_unavailable.json"


def start(env_name, role, mode, force=False):
    from playwright.sync_api import sync_playwright

    from common.config import get_env, load_project, require
    existing = get_session(env_name, role)
    if existing:
        print(f"会话已在运行：{env_name}_{role}（端口 {existing['port']}）。登录过期不用重启：探针打开页面时会自动重新登录。")
        return 0
    mark = _unavailable_mark()
    if not force and mark.exists() and time.time() - mark.stat().st_mtime < 24 * 3600:
        print(f"[跳过] {UNAVAILABLE}（{time.strftime('%m-%d %H:%M', time.localtime(mark.stat().st_mtime))} 试过；要再试加 --force）")
        return 0
    env = get_env(load_project(), env_name)
    base_url = require(env, "trade.base_url" if env.get("trade") else "portal.base_url")
    account = require(env, f"accounts.{role}")
    profile = PROFILE_DIR / f"{env_name}_{role}"
    profile.mkdir(parents=True, exist_ok=True)
    port = _free_port()
    with sync_playwright() as p:
        exe = _executable(p)
        args = [exe, f"--remote-debugging-port={port}", f"--user-data-dir={profile}",
                "--no-first-run", "--no-default-browser-check", "--window-size=1600,950"]
        if mode == "headless":
            args.append("--headless=new")
        if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")   # Linux 下以 root 运行时浏览器要求
        if mode == "minimized":
            args.append("--start-minimized")
        args.append("about:blank")
        pid = _spawn(args)
        deadline = time.time() + 30
        while time.time() < deadline and not alive(port):
            time.sleep(0.5)
        if not alive(port):
            _kill(pid)
            mark.parent.mkdir(parents=True, exist_ok=True)
            mark.write_text(json.dumps({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "port": port, "exe": str(exe)},
                                       ensure_ascii=False), encoding="utf-8")
            print(f"[跳过] {UNAVAILABLE}")
            return 0
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        ctx = browser.contexts[0]
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if mode == "minimized":
            set_window(page, "minimized")
        page.goto(base_url)
        from pages.login_page import LoginPage
        try:
            LoginPage(page, env).login(base_url, account["username"], account["password"])
        except Exception as e:  # noqa: BLE001  已登录（用户目录里有登录状态）时登录页可能直接跳过
            print(f"登录步骤提示：{type(e).__name__}: {str(e)[:150]}（如果页面已是登录后的首页可以忽略）")
        home = page.url
        if mode == "minimized":
            set_window(page, "minimized")
        browser.close()   # 只断开连接，浏览器进程继续运行
    if mark.exists():
        mark.unlink()
    data = load_sessions()
    data[f"{env_name}_{role}"] = {"port": port, "pid": pid, "env": env_name, "role": role, "mode": mode,
                                  "home": home, "started": time.strftime("%Y-%m-%d %H:%M:%S")}
    save_sessions(data)
    print(f"已启动常驻会话 {env_name}_{role}：端口 {port}，窗口{ {'minimized': '最小化', 'normal': '正常', 'headless': '无界面'}[mode] }，"
          f"首页标签已登录。探针脚本会自动复用它；要看操作时执行 show。")
    return 0


def _connect(key):
    s = load_sessions().get(key)
    if not s or not alive(s["port"]):
        return None, None, None
    from playwright.sync_api import sync_playwright
    p = sync_playwright().start()
    return p, p.chromium.connect_over_cdp(f"http://127.0.0.1:{s['port']}"), s


def window(env_name, role, state):
    p, browser, s = _connect(f"{env_name}_{role}")
    if not browser:
        print("没有在运行的会话。")
        return 1
    pages = [pg for c in browser.contexts for pg in c.pages]
    ok = set_window(pages[0], state) if pages else False
    browser.close()
    p.stop()
    print(("已恢复窗口" if state == "normal" else "已最小化") if ok else "改不了窗口状态（无界面模式没有窗口）")
    return 0


def stop(env_name=None, role=None):
    data = load_sessions()
    keys = [f"{env_name}_{role}"] if env_name and role else list(data)
    for key in keys:
        s = data.pop(key, None)
        if not s:
            continue
        if alive(s["port"]):
            p, browser, _ = _connect(key)
            try:
                cdp = browser.new_browser_cdp_session()
                cdp.send("Browser.close")
            except Exception:  # noqa: BLE001
                pass
            finally:
                p.stop()
        print(f"已关闭 {key}")
    save_sessions(data)
    return 0


def status():
    data = load_sessions()
    if not data:
        print("没有常驻会话。")
    for key, s in data.items():
        print(f"{key}：{'运行中' if alive(s['port']) else '已退出'}，端口 {s['port']}，{s.get('mode')}，启动于 {s.get('started')}")
    return 0


def main():
    _console_utf8()
    ap = argparse.ArgumentParser(description="常驻浏览器会话（最小化、复用登录、不抢屏幕）")
    ap.add_argument("action", choices=["start", "stop", "status", "show", "hide"])
    ap.add_argument("--env", default=os.getenv("ZTB_ENV", "local"))
    ap.add_argument("--role", default="agent")
    ap.add_argument("--mode", default=os.getenv("ZTB_BROWSER_MODE", "minimized"), choices=["minimized", "normal", "headless"])
    ap.add_argument("--force", action="store_true", help="上次起不来（24 小时内）也再试一次")
    a = ap.parse_args()
    if a.action == "start":
        return start(a.env, a.role, a.mode, a.force)
    if a.action == "stop":
        explicit = "--env" in sys.argv or "--role" in sys.argv
        return stop(a.env, a.role) if explicit else stop()
    if a.action == "show":
        return window(a.env, a.role, "normal")
    if a.action == "hide":
        return window(a.env, a.role, "minimized")
    return status()


if __name__ == "__main__":
    sys.exit(main())

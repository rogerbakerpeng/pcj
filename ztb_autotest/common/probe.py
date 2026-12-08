"""探针脚本用的已登录页面：在已有数据上单独复现一步，不用整轮重跑用例。

    # .runtime/probe/看分包列表.py，执行：python .runtime/probe/看分包列表.py
    import sys; sys.path.insert(0, ".")
    from common.probe import open_page
    with open_page("test", "agent") as page:
        page.goto(...)
        ...

- **优先复用常驻浏览器**（python tools/browser_session.py start --env test --role agent）：
  连上去开一个新标签，用完只关这个标签；不抢屏幕、不重新登录、首页标签一直保留
- 没有常驻会话时才临时启动一个浏览器（默认无界面；ZTB_BROWSER_MODE=minimized 时有窗口但最小化），
  用 pages/login_page.py 登录并复用 .runtime/auth/ 里的登录状态
- 每个操作默认 30 秒超时（ZTB_PROBE_TIMEOUT_MS），卡住就报错，不无限等；页面取值用 common.miniui.eval_js（也限时）
- 出错时自动保存现场证据到 .runtime/failures/probe_<时间>/
- 只给独立脚本用。用例和造数流程里用 page_as / flow_page_as，不要在 pytest 里调用它
"""
import contextlib
import os
import sys
import time


@contextlib.contextmanager
def open_page(env_name="local", role="agent", mode=None):
    if "pytest" in sys.modules and getattr(sys.modules["pytest"], "_ztb_running", False):
        raise RuntimeError("用例和造数流程里请用 page_as / flow_page_as，不要用 common.probe.open_page")
    from playwright.sync_api import sync_playwright

    from common import evidence
    mode = mode or os.getenv("ZTB_BROWSER_MODE", "headless")
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    try:
        from browser_session import get_session, set_window
    except ImportError:
        get_session = set_window = None
    session = get_session(env_name, role) if get_session else None

    with sync_playwright() as p:
        browser = None
        if session:
            try:
                browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{session['port']}", timeout=15000)
            except Exception as e:  # noqa: BLE001  常驻浏览器失联：不排查，改用临时浏览器
                print(f"[探针] 连不上常驻浏览器（{type(e).__name__}），改用临时浏览器")
        if browser is not None:
            page = evidence.watch(browser.contexts[0].new_page())
            try:
                _ensure_login(page, env_name, role)
                yield from _run(page, evidence)
            finally:
                if not page.is_closed():
                    page.close()          # 只关自己开的标签，浏览器和首页标签保留
                browser.close()           # 断开连接，不关浏览器
            return
        browser = _launch(p, mode)
        try:
            ctx, page = _login(browser, env_name, role)
            if mode == "minimized" and set_window:
                set_window(page, "minimized")
            yield from _run(evidence.watch(page), evidence)
        finally:
            browser.close()


def _run(page, evidence):
    page.set_default_timeout(int(os.getenv("ZTB_PROBE_TIMEOUT_MS", "30000")))   # 卡住 30 秒就报错，不无限等
    page.set_default_navigation_timeout(45000)
    try:
        yield page
    except Exception as e:
        path = evidence.capture(f"probe_{time.strftime('%H%M%S')}", [page], f"{type(e).__name__}: {e}")
        if path:
            print(f"[探针] 出错，现场证据：{path}")
        raise


def _launch(p, mode):
    from common import browser as bc
    choice = bc.load_choice() or bc.choose(p.chromium.executable_path)
    kwargs = {"headless": mode == "headless"}
    if mode == "minimized":
        kwargs["args"] = ["--start-minimized"]
    if choice.get("channel"):
        kwargs["channel"] = choice["channel"]
    return p.chromium.launch(**kwargs)


AUTH_TTL_SECONDS = int(os.getenv("ZTB_AUTH_TTL_MINUTES", "30")) * 60   # 和用例的登录状态有效期一致


def _login(browser, env_name, role):
    """登录状态缓存超过有效期（默认 30 分钟）就重新登录；缓存虽新但服务重启过、打开首页落到登录页的，也重新登录。"""
    from common import browser as bc
    from common.config import get_env, load_project, require
    env = get_env(load_project(), env_name)
    base_url = require(env, "trade.base_url" if env.get("trade") else "portal.base_url")
    auth = bc.RUNTIME_DIR / "auth" / f"{env_name}_{role}.json"
    fresh = auth.exists() and time.time() - auth.stat().st_mtime <= AUTH_TTL_SECONDS
    if fresh:
        ctx = browser.new_context(storage_state=str(auth))
        page = ctx.new_page()
        _open(page, base_url)
        if not _on_login_page(page):
            return ctx, page
        ctx.close()
        print("[探针] 缓存的登录状态已失效（服务可能重启过），重新登录")
    ctx = browser.new_context()
    page = ctx.new_page()
    from pages.login_page import LoginPage
    account = require(env, f"accounts.{role}")
    LoginPage(page, env).login(base_url, account["username"], account["password"])
    auth.parent.mkdir(parents=True, exist_ok=True)
    ctx.storage_state(path=str(auth))
    return ctx, page


def _ensure_login(page, env_name, role):
    """常驻浏览器的新标签：打开首页，落在登录页（登录过期、服务重启过）就在这个标签里重新登录，不用重启浏览器。"""
    from common.config import get_env, load_project, require
    env = get_env(load_project(), env_name)
    base_url = require(env, "trade.base_url" if env.get("trade") else "portal.base_url")
    _open(page, base_url)
    if _on_login_page(page):
        print("[探针] 常驻浏览器的登录已过期，自动重新登录")
        from pages.login_page import LoginPage
        account = require(env, f"accounts.{role}")
        LoginPage(page, env).login(base_url, account["username"], account["password"])


def _open(page, url, tries=3, wait_s=10):
    """打开首页，打不开（如测试环境偶发 TLS 被断 ERR_CONNECTION_CLOSED）隔 wait_s 秒重试；
    都不行抛 RuntimeError 说「环境打不开」，不让探针停在 about:blank 上被误判成页面对象有问题。"""
    last = ""
    for i in range(tries):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if not (page.url or "").startswith(("about:", "chrome-error:")):
                return
            last = page.url
        except Exception as e:  # noqa: BLE001
            last = f"{type(e).__name__}: {str(e).splitlines()[0][:120]}"
        if i < tries - 1:
            print(f"[探针] 打不开 {url}（{last}），{wait_s} 秒后重试（{i + 2}/{tries}）")
            page.wait_for_timeout(wait_s * 1000)
    raise RuntimeError(f"环境打不开：{url}（试了 {tries} 次，最后一次：{last}）。先用 ztb tools/preflight.py --env <环境> 确认，不是页面对象的问题")


def _on_login_page(page):
    """是否停在登录页：地址含 login，或页面上有可见的密码框。"""
    try:
        if "login" in (page.url or "").lower():
            return True
        return page.locator("input[type=password]:visible").count() > 0
    except Exception:  # noqa: BLE001
        return False

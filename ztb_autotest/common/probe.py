"""探针脚本用的已登录页面：在已有数据上单独复现一步，不用整轮重跑用例。

    # .runtime/probe/看分包列表.py，执行：python .runtime/probe/看分包列表.py
    import sys; sys.path.insert(0, ".")
    from common.probe import open_page
    with open_page("local", "agent") as page:
        page.goto(...)
        ...

- 自动选浏览器、用 pages/login_page.py 登录（复用 .runtime/auth/ 里的登录状态），不用每个探针重写登录
- 出错时自动保存现场证据到 .runtime/failures/probe_<时间>/
- 只给独立脚本用。用例和造数流程里用 page_as / flow_page_as，不要在 pytest 里调用它
"""
import contextlib
import sys
import time


@contextlib.contextmanager
def open_page(env_name="local", role="agent", headless=True):
    if "pytest" in sys.modules and getattr(sys.modules["pytest"], "_ztb_running", False):
        raise RuntimeError("用例和造数流程里请用 page_as / flow_page_as，不要用 common.probe.open_page")
    from playwright.sync_api import sync_playwright

    from common import browser as bc
    from common import evidence
    from common.config import get_env, load_project, require
    env = get_env(load_project(), env_name)
    auth = bc.RUNTIME_DIR / "auth" / f"{env_name}_{role}.json"
    with sync_playwright() as p:
        choice = bc.load_choice() or bc.choose(p.chromium.executable_path)
        kwargs = {"headless": headless}
        if choice.get("channel"):
            kwargs["channel"] = choice["channel"]
        b = p.chromium.launch(**kwargs)
        try:
            ctx = b.new_context(storage_state=str(auth)) if auth.exists() else b.new_context()
            page = evidence.watch(ctx.new_page())
            if not auth.exists():
                from pages.login_page import LoginPage
                base_url = require(env, "trade.base_url" if env.get("trade") else "portal.base_url")
                account = require(env, f"accounts.{role}")
                LoginPage(page, env).login(base_url, account["username"], account["password"])
                auth.parent.mkdir(parents=True, exist_ok=True)
                ctx.storage_state(path=str(auth))
            try:
                yield page
            except Exception as e:
                path = evidence.capture(f"probe_{time.strftime('%H%M%S')}", [page], f"{type(e).__name__}: {e}")
                if path:
                    print(f"[探针] 出错，现场证据：{path}")
                raise
        finally:
            b.close()

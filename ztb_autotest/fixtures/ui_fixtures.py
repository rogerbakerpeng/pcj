"""界面用例共用 fixture：浏览器选择、登录状态复用。

登录状态复用：每个角色整次运行只登录一次，登录后的状态存到 .runtime/auth/，
同一次运行以及有效期内的后续运行直接复用，不再每条用例重新登录（界面用例最主要的固定开销）。

    def test_x(page_as):
        page = page_as("agent")          # 已登录的页面
        page = page_as("agent", fresh=True)   # 强制重新登录（如测试登录本身、会话已失效）

造数流程用 flow_page_as(role)（整次运行共用），不要在流程里自己启动 Playwright。

登录动作由 pages/login_page.py 的 LoginPage.login(base_url, username, password) 完成，项目接入时补全。
登录方式随环境不同时（如测试环境走统一登录），在 project.yaml 对应环境的 ui.login 中声明，登录状态按环境分别保存。
页面对象需要区分环境做法时，构造时把 env 传进去：SomePage(page, env)。
"""
import os
import time

import pytest

from common import browser as browser_choice
from common.config import require

AUTH_TTL_SECONDS = int(os.getenv("ZTB_AUTH_TTL_MINUTES", "30")) * 60   # 登录状态有效期，默认 30 分钟


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, playwright):
    """未用 --browser-channel 指定时，自动选择浏览器（见 common/browser.py），不下载。"""
    args = dict(browser_type_launch_args)
    if not args.get("channel"):
        choice = browser_choice.load_choice() or browser_choice.choose(playwright.chromium.executable_path)
        if choice.get("channel"):
            args["channel"] = choice["channel"]
    # 窗口方式：ZTB_BROWSER_MODE=headless（默认，无界面）/ minimized（有窗口但最小化，不抢屏幕）/ normal（正常窗口）
    mode = os.getenv("ZTB_BROWSER_MODE", "headless")
    if mode in ("minimized", "normal"):
        args["headless"] = False
        if mode == "minimized":
            args["args"] = list(args.get("args") or []) + ["--start-minimized"]
    return args


@pytest.fixture(scope="session")
def auth_state(browser, env, request):
    """返回函数 auth_state(role, fresh=False) -> 登录状态文件路径。"""
    env_name = request.config.getoption("--env")
    auth_dir = browser_choice.RUNTIME_DIR / "auth"
    auth_dir.mkdir(parents=True, exist_ok=True)
    done = set()

    def _get(role, fresh=False):
        path = auth_dir / f"{env_name}_{role}.json"
        stale = (not path.exists()) or (time.time() - path.stat().st_mtime > AUTH_TTL_SECONDS)
        if fresh or (stale and role not in done):
            from pages.login_page import LoginPage
            base_url = require(env, "trade.base_url" if env.get("trade") else "portal.base_url")
            account = require(env, f"accounts.{role}")
            ctx = browser.new_context()
            try:
                LoginPage(ctx.new_page(), env).login(base_url, account["username"], account["password"])
                ctx.storage_state(path=str(path))
            finally:
                ctx.close()
            done.add(role)
        return str(path)

    return _get


@pytest.fixture
def page_as(request, browser, browser_context_args, auth_state):
    """返回函数 page_as(role, fresh=False, **context_kwargs) -> 已登录的页面；用例结束自动关闭。
    页面自动挂上接口和控制台监听，用例失败时框架把截图、页面结构、请求记录存到 .runtime/failures/。"""
    from common import evidence
    contexts = []
    request.node._ztb_pages = getattr(request.node, "_ztb_pages", [])

    def _open(role, fresh=False, **context_kwargs):
        ctx = browser.new_context(**{**browser_context_args, **context_kwargs,
                                     "storage_state": auth_state(role, fresh=fresh)})
        contexts.append(ctx)
        page = evidence.watch(ctx.new_page())
        request.node._ztb_pages.append(page)
        return page

    yield _open
    for ctx in contexts:
        ctx.close()


@pytest.fixture(scope="session")
def flow_page_as(browser, browser_context_args, auth_state):
    """造数流程用的已登录页面（整次运行共用，按角色各一个）：flow_page_as("agent")。

    造数流程（flows/）里的页面操作一律用它，**不要在流程里自己启动 Playwright**（sync_playwright）：
    pytest 已经启动了浏览器，再启动一次会报 "Playwright Sync API inside the asyncio loop"，
    绕开它改用子进程又慢又难排查。独立脚本（.runtime/probe/）用 common.probe.open_page。"""
    from common import evidence
    pages, contexts = {}, []

    def _get(role, fresh=False):
        page = pages.get(role)
        if fresh or page is None or page.is_closed():
            ctx = browser.new_context(**{**browser_context_args, "storage_state": auth_state(role, fresh=fresh)})
            contexts.append(ctx)
            page = pages[role] = evidence.watch(ctx.new_page())
        return page

    yield _get
    for ctx in contexts:
        ctx.close()


@pytest.fixture
def data_at(request, env, login_as):
    """取某条业务链走到某阶段的数据，框架固定按「缓存 → 借现成 → 重造」（common/flowbase.py）：

        ctx = data_at("采购公告已发布", flow="gkzb")                 # 只读用例
        ctx = data_at("采购公告已发布", flow="gkzb", shared=False)   # 会改状态的用例：借一条没被占用的或重造

    flow 是 flows/<flow>_flow.py 的短名，类要继承 common.flowbase.StageFlow 并实现 still_valid、find_existing。
    测试环境（没有数据库）同样能用：still_valid / find_existing 走列表页回读。create_data: false 的环境跳过。"""
    from common.datasets import DatasetStore
    from common.flowbase import find_flow
    if env.get("create_data", True) is False:
        pytest.skip(f"环境 {env.get('_name')} 不允许新建数据（create_data: false），请用 test_data 登记的专用数据")
    database = request.getfixturevalue("db") if env.get("db") else None
    store = DatasetStore(env.get("_name", "local"))

    def _get(stage, flow="project", shared=True):
        cls = find_flow(flow)
        page_as = lambda role="agent", **kw: request.getfixturevalue("flow_page_as")(role, **kw)  # noqa: E731
        return cls(login_as, database, env, page_as=page_as).obtain(stage, shared=shared, store=store)

    return _get

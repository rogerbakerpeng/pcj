"""用例失败时自动留证据：截图、页面结构、可见的弹窗和遮罩、接口请求、控制台错误。

一次试点中，AI 为了弄清一个失败写了 59 次探针脚本，还把「列表每页只显示 12 条」误判成「数据刷新延迟」，多跑了好几轮。
有了现场证据，先看证据再下结论，大部分问题不用再写探针。

由 fixtures/ui_fixtures.py 的 page_as 自动挂上监听，conftest.py 在失败时调用 capture()。
证据目录：.runtime/failures/<用例>/，run_req.py 的失败摘要里会给出路径。
"""
import json
import re
import time
from collections import deque
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FAIL_DIR = ROOT / ".runtime" / "failures"
SECRET = re.compile(r"(pass(word)?|pwd|token|secret|mima)=[^&\s]*", re.I)


def watch(page):
    """给页面挂上接口和控制台监听（保留最近 80 条请求、30 条控制台错误）。"""
    log = {"requests": deque(maxlen=80), "console": deque(maxlen=30)}

    def on_response(resp):
        req = resp.request
        if req.resource_type in ("xhr", "fetch", "document"):
            log["requests"].append({"t": time.strftime("%H:%M:%S"), "method": req.method,
                                    "status": resp.status, "url": SECRET.sub(r"\1=***", req.url)[:300]})

    def on_failed(req):
        log["requests"].append({"t": time.strftime("%H:%M:%S"), "method": req.method, "status": "failed",
                                "url": SECRET.sub(r"\1=***", req.url)[:300], "error": str(req.failure)[:200]})

    def on_console(msg):
        if msg.type in ("error", "warning"):
            log["console"].append(f"[{msg.type}] {msg.text[:300]}")

    page.on("response", on_response)
    page.on("requestfailed", on_failed)
    page.on("console", on_console)
    page.on("pageerror", lambda err: log["console"].append(f"[pageerror] {str(err)[:300]}"))
    page._ztb_log = log
    return page


_VISIBLE_JS = """
() => {
  const vis = e => { const r = e.getBoundingClientRect(); const s = getComputedStyle(e);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const pick = sel => [...document.querySelectorAll(sel)].filter(vis).slice(0, 10).map(e =>
    ({cls: (e.className || '').toString().slice(0, 80), text: (e.innerText || '').trim().slice(0, 200)}));
  return {
    dialogs: pick('.mini-window, .mini-messagebox, .layui-layer, .el-dialog, [role=dialog], .modal'),
    masks: pick('.mini-modal, .layui-layer-shade, .el-overlay, .modal-backdrop, [id^=__modal]'),
    pagers: pick('.mini-pager, .layui-laypage, .el-pagination, .pagination'),
  };
}
"""


def _safe(nodeid):
    return re.sub(r'[\\/:*?"<>|\s\[\]]+', "_", nodeid.split("::", 1)[-1])[:100]


def capture(nodeid, pages, error_text=""):
    """把失败现场写到 .runtime/failures/<用例>/，返回目录路径（相对 ztb_autotest）；没有页面时返回空。"""
    pages = [p for p in pages if p is not None]
    if not pages:
        return ""
    d = FAIL_DIR / _safe(nodeid)
    d.mkdir(parents=True, exist_ok=True)
    summary = {"用例": nodeid, "时间": time.strftime("%Y-%m-%d %H:%M:%S"), "错误": error_text[:1500], "页面": []}
    for i, page in enumerate(pages, 1):
        info = {"序号": i}
        try:
            if page.is_closed():
                info["状态"] = "已关闭"
                summary["页面"].append(info)
                continue
            info["地址"] = SECRET.sub(r"\1=***", page.url)
            info["标题"] = page.title()
            page.screenshot(path=str(d / f"page{i}.png"), full_page=True)
            frames = []
            for f in page.frames:
                entry = {"name": f.name, "url": SECRET.sub(r"\1=***", f.url)[:300]}
                try:
                    entry.update(f.evaluate(_VISIBLE_JS))
                except Exception as e:  # noqa: BLE001  跨域或已卸载的 frame
                    entry["读取失败"] = type(e).__name__
                frames.append(entry)
            info["frames"] = frames
            (d / f"page{i}.html").write_text(page.content()[:500_000], encoding="utf-8")
            log = getattr(page, "_ztb_log", None)
            if log:
                info["最近请求"] = list(log["requests"])[-30:]
                info["异常请求"] = [r for r in log["requests"] if r["status"] == "failed" or
                                (isinstance(r["status"], int) and r["status"] >= 400)]
                info["控制台错误"] = list(log["console"])
        except Exception as e:  # noqa: BLE001  取证据本身失败不影响用例结果
            info["取证失败"] = f"{type(e).__name__}: {e}"
        summary["页面"].append(info)
    (d / "现场.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    return d.relative_to(ROOT).as_posix()

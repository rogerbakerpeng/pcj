"""照真实页面点出模块清单（上线前全量测试第一步）。

登录后从首页开始：一级入口（顶部菜单、首页卡片、导航）逐个点开，点开后新冒出来的菜单项是二级，再往下是三级；
点到打开了页面的就是叶子，记下页面地址、页面上的按钮（据此猜目标深度），每页截图。只点菜单和入口，不点保存、提交、删除。

    ztb tools/module_inventory.py --env test --role admin --end 管理端                     # 全部一级
    ztb tools/module_inventory.py --env test --role admin --end 管理端 --only 专家管理      # 只点一个一级（大系统分批点）
    ztb tools/module_inventory.py --env test --role expert --end 专家端 --skip 退出 --depth 2

结果合并进 requirements/<日期>_上线前全量测试/模块清单.md（已有的行不动，只追加新行），截图在同目录 截图/清单/。
点完后 AI **必须看截图补漏**：首页的卡片、图标、页签、悬停才出现的菜单，脚本可能认不出来，按截图补行。
一个一级下面菜单很多时，命令可能跑十几分钟：按 --only 分批跑，或把命令超时设长。
"""
import argparse
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

DANGER = re.compile(r"退出|注销|登出|删除|提交|保存|审核|审批|作废|撤回|发送|确定|确认|清空|重置|修改密码|下载|导出|打印|关闭|取消|刷新|帮助|切换|全屏|消息|待办|返回|上一|下一|首页|更多")
MENU_HINT = re.compile(r"menu|nav|tree|side|item|tab|card|entry|module|app|tile|link", re.I)

_ITEMS_JS = r"""() => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight) && getComputedStyle(e).visibility !== 'hidden');
  const own = e => [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
  const txt = e => ((e.innerText || '') + '').trim().replace(/\s+/g, ' ');
  const seen = new Set(), out = [];
  for (const e of document.querySelectorAll('a, li, span, div, [onclick], [role=menuitem], .mini-menuitem, .mini-tree-nodetext, .mini-tab')) {
    if (!vis(e)) continue;
    let t = own(e) || (e.children.length <= 3 ? txt(e) : '');
    t = t.replace(/^[\d.、\s]+/, '').slice(0, 20);
    if (!t || t.length < 2 || t.length > 14 || seen.has(t)) continue;
    const tag = e.tagName.toLowerCase();
    let p = e, hint = '';
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) hint += ' ' + (p.className || '') + ' ' + (p.id || '');
    const clicky = tag === 'a' || tag === 'li' || e.onclick || e.getAttribute('onclick') || e.closest('a,li,[onclick]');
    if (!clicky && !/menu|nav|tree|tab|card|item|entry|module|tile/i.test(hint)) continue;
    seen.add(t);
    out.push({t, hint: hint.slice(0, 200), button: !!e.closest('.mini-button, button')});
    if (out.length >= 300) break;
  }
  return out;
}"""


def _items(page):
    from common import miniui
    out = {}
    for fr in page.frames:
        if fr.is_detached():
            continue
        for it in miniui.try_eval(fr, _ITEMS_JS, timeout=5000) or []:
            if it["button"]:
                continue
            out.setdefault(it["t"], it)
    return out


def _frames(page):
    return {f.url for f in page.frames if not f.is_detached() and f.url and not f.url.startswith("about:")}


def _content(page, before_frames, before_url):
    """点完之后打开的页面：新出现的 frame（取最后一个）或主页面地址变化；都没有返回 None（说明只是展开了菜单）。"""
    new = [f for f in page.frames if not f.is_detached() and f.url and not f.url.startswith("about:") and f.url not in before_frames]
    if new:
        return new[-1]
    if page.url != before_url:
        return page.main_frame
    return None


def _buttons(frame):
    from common import miniui
    return [b for b in dict.fromkeys(miniui.buttons(frame) or []) if 1 < len(b) <= 8][:20]


def _path_of(url, base):
    return url[len(base):] if base and url.startswith(base) else re.sub(r"^https?://[^/]+", "", url)


class Crawler:
    def __init__(self, page, home, args, outdir, base):
        self.page, self.home, self.a, self.outdir, self.base = page, home, args, outdir, base
        self.found = []     # (路径, 页面地址, 按钮, 截图, 报错)
        self.n = 0
        self.keep = list(page.context.pages)    # 常驻浏览器原有的标签不关

    def reset(self):
        from common import miniui
        for extra in self.page.context.pages:          # 上一次点开的新标签页关掉
            if extra is not self.page and extra not in self.keep:
                try:
                    extra.close()
                except Exception:  # noqa: BLE001
                    pass
        miniui.goto(self.page, self.home)
        miniui.sleep(self.page, 2)

    def click(self, text):
        from page_survey import _CLICK_JS
        from common import miniui
        before_frames, before_url = _frames(self.page), self.page.url
        before_pages = list(self.page.context.pages)
        before_items = _items(self.page)
        for fr in reversed(self.page.frames):
            if fr.is_detached():
                continue
            if miniui.try_eval(fr, _CLICK_JS, text, timeout=5000):
                break
            miniui.sleep(self.page, 0.3)     # 点击引起跳转时 evaluate 拿不到返回值：地址或标签页变了就算点到了
            if self.page.url != before_url or _frames(self.page) != before_frames or len(self.page.context.pages) != len(before_pages):
                break
        else:
            return None, {}
        last = None
        for _ in range(self.a.wait):            # 等 frame 和地址稳定
            miniui.sleep(self.page, 1)
            cur = (tuple(sorted(_frames(self.page))), self.page.url)
            if cur == last:
                break
            last = cur
        content = _content(self.page, before_frames, before_url)
        popups = [p for p in self.page.context.pages if p not in before_pages]
        if popups:                                  # 在新标签页打开的
            try:
                popups[-1].wait_for_load_state("domcontentloaded", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
            content = popups[-1].main_frame
        after = _items(self.page)
        new = {t: v for t, v in after.items() if t not in before_items}
        return content, new

    def record(self, path, frame):
        from common import miniui
        self.n += 1
        shot = self.outdir / ("_".join(path).replace("/", "／").replace("\\", "／") + ".png")
        try:
            (frame.page if frame else self.page).screenshot(path=str(shot))
        except Exception:  # noqa: BLE001
            shot = None
        url = _path_of(frame.url, self.base) if frame else ""
        btns = _buttons(frame) if frame else []
        errs = miniui.errors(frame) if frame else []
        self.found.append((path, url, btns, shot, errs))
        print(f"  [{self.n}] {' > '.join(path)}  {url[:70]}  按钮：{'、'.join(btns[:8]) or '-'}", flush=True)

    def walk(self, path, depth):
        """path 是要依次点的文字。点最后一个：打开了页面 → 记叶子；只冒出新菜单 → 往下点（不超过 depth）。"""
        self.reset()
        content, new = None, {}
        for i, t in enumerate(path):
            content, new = self.click(t)
            if content is None and not new and i < len(path) - 1:
                print(f"  [跳过] 点不到「{t}」（{' > '.join(path)}）", flush=True)
                return
        children = [t for t, v in new.items() if not DANGER.search(t)]
        if content is not None or not children or len(path) >= depth:
            self.record(path, content)
            return
        if len(path) == 1 and content is None:
            self.record(path, None)     # 一级只是展开菜单：也记一行，便于看截图补漏
        for c in children[: self.a.max]:
            if time.time() > self.a.deadline:
                print("  [到时间] 本次先点到这里，用 --only 分批继续", flush=True)
                return
            self.walk(path + [c], depth)


def _rel(p):
    try:
        return Path(p).relative_to(ROOT)
    except ValueError:
        return p


def main():
    ap = argparse.ArgumentParser(description="照真实页面点出模块清单（只点菜单和入口）")
    ap.add_argument("--env", required=True)
    ap.add_argument("--role", required=True)
    ap.add_argument("--end", required=True, help="端的名字，如 管理端、专家端、投标人端")
    ap.add_argument("--dir", help="全量测试目录（默认 requirements/<最新日期>_上线前全量测试）")
    ap.add_argument("--only", action="append", default=[], help="只点这些一级（可重复）")
    ap.add_argument("--skip", action="append", default=[], help="不点这些一级（可重复）")
    ap.add_argument("--depth", type=int, default=3, help="最多点几级（默认 3）")
    ap.add_argument("--max", type=int, default=60, help="每级最多点几个")
    ap.add_argument("--wait", type=int, default=12, help="每次点击后最多等几秒")
    ap.add_argument("--minutes", type=int, default=40, help="最多跑几分钟（到时间先停，结果照样写入）")
    a = ap.parse_args()
    a.deadline = time.time() + a.minutes * 60

    from common import inventory, probe
    from common.config import get_env, load_project, require
    env = get_env(load_project(), a.env)
    base = require(env, "trade.base_url" if env.get("trade") else "portal.base_url").rstrip("/")
    base_root = re.match(r"^https?://[^/]+", base).group(0)
    d = inventory.resolve_dir(a.dir)
    outdir = d / "截图" / "清单" / a.end
    outdir.mkdir(parents=True, exist_ok=True)

    with probe.open_page(a.env, a.role) as page:
        from common import miniui
        miniui.sleep(page, 2)
        home = page.url
        page.screenshot(path=str(outdir / "首页.png"))
        firsts = [t for t in _items(page) if not DANGER.search(t)]
        if a.only:
            firsts = [t for t in firsts if any(o in t or t in o for o in a.only)] or a.only
        firsts = [t for t in firsts if not any(s in t for s in a.skip)]
        print(f"[清单] {a.end}：首页认出 {len(firsts)} 个一级入口：{'、'.join(firsts[:40])}", flush=True)
        c = Crawler(page, home, a, outdir, base_root)
        for t in firsts[: a.max]:
            if time.time() > a.deadline:
                print("[清单] 到时间，先写入已点到的；用 --only 分批继续", flush=True)
                break
            c.walk([t], a.depth)

    head, rows, tail = inventory.load_modules(d)
    have = {inventory.key(r) for r in rows}
    added = 0
    for path, url, btns, shot, errs in c.found:
        lv = (path + ["", "", ""])[:3]
        k = (a.end, *lv)
        if k in have:
            continue
        have.add(k)
        rows.append({"编号": inventory.next_id(rows), "端": a.end, "一级": lv[0], "二级": lv[1], "三级": lv[2],
                     "页面地址": url, "页面按钮": "、".join(btns), "目标深度": inventory.guess_depth(btns) if url else "L0",
                     "实测深度": "", "状态": "未测",
                     "证据": str(shot.relative_to(d)).replace("\\", "/") if shot else "",
                     "缺陷": "", "备注": ("打开时页面有报错：" + "、".join(errs[:3])) if errs else ""})
        added += 1
    inventory.save_modules(d, head, rows, tail)
    if not (d / "缺陷清单.md").exists():
        inventory.write_table(d / "缺陷清单.md", inventory.DEFECT_HEAD, [], inventory.DEFECT_COLS)
    print(f"\n[清单] 新增 {added} 行，共 {len(rows)} 行 → {_rel(d)}/模块清单.md；截图在 {_rel(outdir)}")
    print("[清单] 下一步：看截图补漏（首页卡片、图标、页签），把不测的标「不测」并写原因，再请人确认清单。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""一条命令摸清页面结构：登录后的外壳、各 iframe、菜单文字、控件、表格（含分页）、按钮、提示条和弹窗。

学页面通用方法（0-2）、摸一个新页面时先跑它，不要一个 frame 一个 frame 地手写探针：
每次让 AI 自己写探针、跑、看结果都是一次模型往返（实测约 1 分钟），这条命令一次给全。

    ztb tools/page_survey.py --env test --role bidder_1                         # 首页：外壳、frame、菜单
    ztb tools/page_survey.py --env test --role bidder_1 --menu 人员信息          # 点菜单后的列表页
    ztb tools/page_survey.py --env test --role bidder_1 --menu 人员信息 --click 新增职业人员   # 再点按钮，看打开的表单
    ztb tools/page_survey.py --env test --role bidder_1 --login-page            # 只看登录页（不登录）

--menu / --click 可以重复写，按顺序依次点；只点不保存，不产生数据。
结果打印在屏幕上，同时写到 .runtime/probe/survey_<时间>.md，截图在同目录。
优先复用常驻浏览器（tools/browser_session.py start），没有就临时启动一个并登录。
"""
import argparse
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_FRAME_JS = r"""() => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || (e.getClientRects && e.getClientRects().length)));
  const txt = e => ((e.innerText || e.value || '') + '').trim().replace(/\s+/g, ' ');
  const own = e => [...e.childNodes].filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
  const out = {url: location.href, title: document.title, mini: typeof mini !== 'undefined'};
  out.iframes = [...document.querySelectorAll('iframe')].map(f => ({id: f.id, name: f.name,
      src: (f.getAttribute('src') || '').slice(0, 140), visible: vis(f)}));
  const seen = new Set(); out.clickables = [];
  for (const e of document.querySelectorAll('a, button, li, [onclick], [role=menuitem], .mini-menuitem, .mini-tree-nodetext, .mini-tab, span, div')) {
    if (!vis(e)) continue;
    const t = (own(e) || (e.children.length <= 2 ? txt(e) : '')).slice(0, 20);
    if (!t || t.length > 16 || seen.has(t)) continue;
    const tag = e.tagName.toLowerCase();
    const clicky = tag === 'a' || tag === 'button' || tag === 'li' || e.onclick || e.getAttribute('onclick')
        || /menu|nav|tab|tree|btn|button|item/i.test(e.className + '');
    if (!clicky) continue;
    seen.add(t);
    out.clickables.push(t + (e.id ? '#' + e.id : '') + (tag === 'button' ? '(button)' : ''));
    if (out.clickables.length >= 80) break;
  }
  out.inputs = [...document.querySelectorAll('input, textarea, select')].filter(e => vis(e) && e.type !== 'hidden'
      && !e.closest('.mini-buttonedit, .mini-textbox, .mini-combobox, .mini-datepicker, .mini-checkbox, .mini-radiobuttonlist, .mini-checkboxlist, .mini-spinner, .mini-textarea'))
      .slice(0, 20).map(e => ({tag: e.tagName.toLowerCase(), type: e.type, id: e.id, name: e.name,
          cls: (e.className + '').slice(0, 60), placeholder: e.placeholder || ''}));
  out.notices = [...document.querySelectorAll('[class*=toast], [class*=message], [class*=notice], [class*=tip], [class*=alert], .mini-messagebox, .layui-layer')]
      .filter(e => vis(e) && txt(e)).slice(0, 8).map(e => (e.className + '').slice(0, 40) + ': ' + txt(e).slice(0, 80));
  out.windows = [...document.querySelectorAll('.mini-window')].filter(vis).map(w => {
      const f = w.querySelector('iframe'); const h = w.querySelector('.mini-panel-title');
      return (h ? txt(h) : '') + ' -> ' + (f ? (f.getAttribute('src') || '').slice(0, 100) : '(无 iframe)'); });
  out.pagers = [];
  if (out.mini && mini.findControls) {
    try {
      for (const g of mini.findControls(c => c.type === 'datagrid' || c.type === 'treegrid')) {
        const p = {id: g.id, rows: (g.getData() || []).length};
        try { p.total = g.getTotalCount(); p.page = g.getPageIndex() + 1; p.size = g.getPageSize(); } catch (e) {}
        out.pagers.push(p);
      }
    } catch (e) {}
  }
  return out;
}"""

_CLICK_JS = r"""(text) => {
  const vis = e => !!(e && (e.offsetWidth || e.offsetHeight || (e.getClientRects && e.getClientRects().length)));
  const norm = s => ((s || '') + '').replace(/\s+/g, '').replace(/^[\d.、\s]+/, '');
  const want = norm(text);
  let best = null;
  for (const e of document.querySelectorAll('a, button, li, span, div, [onclick], .mini-button, .mini-menuitem, .mini-tree-nodetext, .mini-tab')) {
    if (!vis(e)) continue;
    const t = norm(e.innerText || e.value);
    if (t !== want && !(t.endsWith(want) && t.length <= want.length + 3)) continue;
    if (!best || best.contains(e)) best = e;        // 取最里层那个
  }
  if (!best) return false;
  const btn = best.closest('.mini-button');
  if (btn && typeof mini !== 'undefined' && mini.get(btn.id) && mini.get(btn.id).fire) { mini.get(btn.id).fire('click'); return 'mini-button'; }
  const target = best.closest('a, button, li, [onclick]') || best;
  target.scrollIntoView && target.scrollIntoView({block: 'center'});
  target.click();
  return target.tagName.toLowerCase();
}"""


def _snapshot(page):
    from common import miniui
    rows = []
    for fr in page.frames:
        if fr.is_detached():
            continue
        info = miniui.try_eval(fr, _FRAME_JS, timeout=5000)
        if info:
            info["frame_name"] = fr.name
            rows.append(info)
    return rows


def _report(page, title, out, shot_dir, idx):
    from common import miniui
    lines = [f"\n## {title}", f"- 当前地址：{page.url}"]
    frames = _snapshot(page)
    for i, f in enumerate(frames):
        lines.append(f"\n### frame {i}：{f['url'][-120:]}  （name={f['frame_name'] or '-'}，MiniUI={'有' if f['mini'] else '无'}，标题={f['title'][:30]!r}）")
        if f["iframes"]:
            lines.append("- 内嵌 iframe：" + "；".join(f"#{x['id'] or '-'} name={x['name'] or '-'} {x['src']}{'' if x['visible'] else '（隐藏）'}" for x in f["iframes"]))
        if f["inputs"]:
            lines.append("- 普通输入框：" + "；".join(f"{x['tag']}[{x['type']}] id={x['id'] or '-'} name={x['name'] or '-'} class={x['cls'] or '-'} 提示={x['placeholder'] or '-'}" for x in f["inputs"]))
        if f["clickables"]:
            lines.append("- 可点的文字：" + "、".join(f["clickables"]))
        if f["pagers"]:
            lines.append("- 表格：" + "；".join(f"{p['id']} 本页 {p['rows']} 行" + (f"，共 {p.get('total')} 条，第 {p.get('page')} 页，每页 {p.get('size')}" if 'total' in p else "") for p in f["pagers"]))
        if f["notices"]:
            lines.append("- 提示条/提示框：" + "；".join(f["notices"]))
        if f["windows"]:
            lines.append("- MiniUI 弹窗：" + "；".join(f["windows"]))
    forms = miniui.dump_form(page, timeout=8000)
    if forms:
        lines.append("\n### MiniUI 控件（dump_form）")
        for info in forms:
            lines.append(f"- frame {info['url'][-100:]}  validate={info.get('validate')}  上传控件={info.get('uploads')}")
            for c in info["controls"]:
                flag = ("*" if c["required"] else " ") + ("" if c["visible"] else "(隐藏)")
                opts = f" 选项{c.get('optionCount')}: {c.get('options')[:6]}" if c.get("options") else ""
                lines.append(f"  - {flag}{c['id']} {c['type']} {c.get('label') or ''} 值={c['value']!r}{opts}")
            for g in info["grids"]:
                lines.append(f"  - [表格] {g['id']} 行数={g['rows']} 多选={g['multi']} 列={g['cols'][:14]}")
            lines.append(f"  - [按钮] {[b['text'] or '#' + b['id'] for b in info['buttons'] if b['text'] or b['id']]}")
            if info["boxes"]:
                lines.append(f"  - [弹窗] {info['boxes']}")
    dialogs = miniui.native_dialogs(page) if hasattr(miniui, "native_dialogs") else []
    if dialogs:
        lines.append(f"- 浏览器原生弹框：{dialogs}")
    shot = shot_dir / f"survey_{idx}.png"
    try:
        page.screenshot(path=str(shot), full_page=False)
        lines.append(f"- 截图：{shot.relative_to(ROOT)}")
    except Exception:  # noqa: BLE001
        pass
    text = "\n".join(lines)
    print(text)
    out.append(text)


def _click(page, text, wait_s):
    from common import miniui
    before = {f.url for f in page.frames}
    for fr in reversed(page.frames):           # 里层 frame 优先（内容区按钮），外壳菜单其次
        if fr.is_detached():
            continue
        how = miniui.try_eval(fr, _CLICK_JS, text, timeout=5000)
        if how:
            break
    else:
        print(f"[摸页面] 没找到可见的「{text}」，看上面「可点的文字」换个写法")
        return False
    end = time.time() + wait_s
    last = None
    while time.time() < end:                    # 等 frame 数量和地址稳定 2 秒
        miniui.sleep(page, 1)
        cur = tuple(sorted(f.url for f in page.frames))
        if cur == last:
            break
        last = cur
    new = [f.url for f in page.frames if f.url not in before]
    print(f"[摸页面] 已点「{text}」（{how}，在 frame {fr.url[-60:]}）；新出现的 frame：{[u[-80:] for u in new] or '无'}")
    return True


def main():
    ap = argparse.ArgumentParser(description="一条命令摸清页面结构（只点不保存）")
    ap.add_argument("--env", required=True)
    ap.add_argument("--role", required=True)
    ap.add_argument("--menu", action="append", default=[], help="依次点的菜单文字，可重复")
    ap.add_argument("--click", action="append", default=[], help="菜单之后依次点的按钮文字，可重复（不要点保存、提交、删除）")
    ap.add_argument("--login-page", action="store_true", help="只看登录页，不登录")
    ap.add_argument("--wait", type=int, default=15, help="每次点击后最多等几秒让页面稳定")
    a = ap.parse_args()

    for t in a.click:
        if any(k in t for k in ("保存", "提交", "删除", "确认", "上报", "办结", "作废", "注销")):
            print(f"[摸页面] 不点「{t}」：只摸结构，会改数据的按钮在探针里对自己的 AUTO_ 数据做")
            return 2

    from common import probe
    from common.config import get_env, load_project, require
    env = get_env(load_project(), a.env)
    base_url = require(env, "trade.base_url" if env.get("trade") else "portal.base_url")
    stamp = time.strftime("%Y%m%d_%H%M%S")
    shot_dir = ROOT / ".runtime" / "probe"
    shot_dir.mkdir(parents=True, exist_ok=True)
    out = [f"# 页面结构（{a.env} / {a.role}，{time.strftime('%Y-%m-%d %H:%M')}）"]

    if a.login_page:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            b = p.chromium.launch(headless=os.getenv("ZTB_BROWSER_MODE", "headless") == "headless")
            page = b.new_page()
            probe._open(page, base_url)
            page.wait_for_timeout(3000)
            _report(page, "登录页", out, shot_dir, f"{stamp}_login")
            b.close()
    else:
        with probe.open_page(a.env, a.role) as page:
            if (page.url or "").startswith("about:"):
                probe._open(page, base_url)
            if probe._on_login_page(page):
                print("[摸页面] 落在登录页且自动登录没成功：检查这个环境的账号配置（ztb tools/preflight.py --env <环境>），不要重启浏览器")
                return 1
            page.wait_for_timeout(3000)
            n = 0
            _report(page, "首页", out, shot_dir, f"{stamp}_{n}")
            for t in a.menu + a.click:
                n += 1
                if not _click(page, t, a.wait):
                    break
                _report(page, f"点「{t}」之后", out, shot_dir, f"{stamp}_{n}")

    path = shot_dir / f"survey_{stamp}.md"
    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    print(f"\n[摸页面] 结果已写到 {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

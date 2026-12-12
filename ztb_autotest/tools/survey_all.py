"""按模块清单批量冒烟：逐个打开清单里有「页面地址」的模块，看能不能打开、有没有报错、表格有没有数据，每页截图。

    ztb tools/survey_all.py --env test --role admin --end 管理端                    # 该端所有未测模块
    ztb tools/survey_all.py --env test --role admin --end 管理端 --only 专家管理      # 只冒烟一个一级

只打开页面、不点任何按钮。打开正常的把实测深度记为 L0（清单状态仍是「未测」，写入测试还要做）；
打不开、有报错的写进备注，由 AI 看截图判断是缺陷还是直达地址要带参数（带参数的从菜单点进去再测）。
"""
import argparse
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_CHECK_JS = r"""() => {
  const t = (document.body ? document.body.innerText : '').slice(0, 3000);
  const bad = /404|500|系统出现|出现了一点故障|找不到|不存在|无权限|没有权限|Exception|错误/.exec(t);
  let rows = null;
  try { if (typeof mini !== 'undefined' && mini.findControls) {
    const g = mini.findControls(c => c.type === 'datagrid' || c.type === 'treegrid');
    if (g.length) rows = (g[0].getData() || []).length; } } catch (e) {}
  return {title: document.title, bad: bad ? t.slice(Math.max(0, bad.index - 20), bad.index + 40).replace(/\s+/g, ' ') : '', rows,
          empty: t.trim().length < 5};
}"""


def _rel(p):
    try:
        return Path(p).relative_to(ROOT)
    except ValueError:
        return p


def main():
    ap = argparse.ArgumentParser(description="按模块清单批量冒烟（只打开页面）")
    ap.add_argument("--env", required=True)
    ap.add_argument("--role", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--dir")
    ap.add_argument("--only", action="append", default=[], help="只冒烟这些一级")
    ap.add_argument("--all", action="store_true", help="已测过的也重新冒烟（默认只冒烟未测的）")
    a = ap.parse_args()

    from common import inventory as inv
    from common import miniui, probe
    from common.config import get_env, load_project, require
    env = get_env(load_project(), a.env)
    base = require(env, "trade.base_url" if env.get("trade") else "portal.base_url")
    d = inv.resolve_dir(a.dir)
    head, rows, tail = inv.load_modules(d)
    todo = [r for r in rows if r["端"] == a.end and r["页面地址"] and (a.all or (r["状态"] or "未测") == "未测")
            and (not a.only or r["一级"] in a.only)]
    if not todo:
        print("没有要冒烟的模块（清单里该端没有带页面地址的未测模块）")
        return 0
    outdir = d / "截图" / "冒烟" / a.end
    outdir.mkdir(parents=True, exist_ok=True)
    ok = bad = 0
    with probe.open_page(a.env, a.role) as page:
        for r in todo:
            url = r["页面地址"] if r["页面地址"].startswith("http") else urljoin(re.match(r"^https?://[^/]+", base).group(0), r["页面地址"])
            miniui.goto(page, url)
            miniui.sleep(page, 3)
            res = miniui.try_eval(page.main_frame, _CHECK_JS, timeout=8000) or {"bad": "页面没有响应", "rows": None, "empty": True}
            shot = outdir / f"{r['编号']}.png"
            try:
                page.screenshot(path=str(shot))
            except Exception:  # noqa: BLE001
                pass
            ev = str(shot.relative_to(d)).replace("\\", "/")
            if res["bad"] or res["empty"]:
                bad += 1
                note = f"冒烟：{res['bad'] or '空白页'}（直达地址可能要带参数，从菜单点进去再看）"
                r["备注"] = (r["备注"] + "；" if r["备注"] else "") + note
                print(f"  ✘ {r['编号']} {r['一级']} > {r['二级']} {r['三级']}：{note}", flush=True)
            else:
                ok += 1
                if inv.depth_num(r["实测深度"]) < 0:
                    r["实测深度"] = "L0"
                print(f"  ✔ {r['编号']} {r['一级']} > {r['二级']} {r['三级']}：{res['title'][:20]}，表格 {res['rows']} 行", flush=True)
            if ev not in r["证据"]:
                r["证据"] = (r["证据"] + "；" if r["证据"] else "") + ev
    inv.save_modules(d, head, rows, tail)
    print(f"\n冒烟 {len(todo)} 个：打开正常 {ok}，有问题 {bad}。清单已更新，截图在 {_rel(outdir)}；有问题的先看截图再定性")
    return 0


if __name__ == "__main__":
    sys.exit(main())

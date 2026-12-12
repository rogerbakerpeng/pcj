"""从模块清单和缺陷清单生成上线前全量测试报告（不手写报告）。

    ztb tools/coverage_report.py                          # 默认 requirements/<最新日期>_上线前全量测试
    ztb tools/coverage_report.py --dir requirements/20261212_上线前全量测试

输出 <目录>/测试报告.md：概览 → 有问题 → 需协助 → 未测 → 已测（端 / 一级 / 二级 / 三级、实测深度）→ 不测。
同时检查清单本身：通过却没到目标深度又没写原因、需协助没写「已试」、有问题没挂缺陷号、通过没证据——这些列在报告最后和屏幕上，先补清单再交报告。
"""
import argparse
import collections
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _path(r):
    return " > ".join(x for x in (r["一级"], r["二级"], r["三级"]) if x)


def build(d):
    from common import inventory as inv
    _, rows, _ = inv.load_modules(d)
    _, defects, _ = inv.load_defects(d)
    if not rows:
        raise SystemExit(f"{d}/模块清单.md 里没有模块，先用 tools/module_inventory.py 生成")
    by_status = collections.Counter(r["状态"] or "未测" for r in rows)
    ends = sorted({r["端"] for r in rows})
    defect_ids = {x["编号"] for x in defects}
    sev = collections.Counter(x["严重度"] for x in defects if x["状态"] not in ("不是缺陷",))

    problems = []
    for r in rows:
        st, tgt, got = r["状态"] or "未测", inv.depth_num(r["目标深度"]), inv.depth_num(r["实测深度"])
        rid = f"{r['编号']} {r['端']} {_path(r)}"
        if st not in inv.STATUSES:
            problems.append(f"{rid}：状态「{st}」不是 {'/'.join(inv.STATUSES)} 之一")
        if st in ("通过", "有问题") and got < 0:
            problems.append(f"{rid}：标了「{st}」但没填实测深度")
        if st == "通过" and 0 <= got < tgt and not r["备注"]:
            problems.append(f"{rid}：实测 {r['实测深度']} 低于目标 {r['目标深度']}，备注没写原因（测浅了就不能算通过）")
        if st == "通过" and not r["证据"]:
            problems.append(f"{rid}：通过但没有证据（截图、数据编号）")
        if st == "有问题" and not r["缺陷"]:
            problems.append(f"{rid}：有问题但没挂缺陷编号")
        for dno in [x.strip() for x in r["缺陷"].replace("，", ",").replace("、", ",").split(",") if x.strip()]:
            if dno not in defect_ids:
                problems.append(f"{rid}：缺陷 {dno} 不在缺陷清单里")
        if st == "需协助" and "已试" not in r["备注"]:
            problems.append(f"{rid}：需协助但备注没写「已试：…」（先按阻塞前必试清单试过再找人）")
        if st == "不测" and not r["备注"]:
            problems.append(f"{rid}：不测但没写原因")
    for x in defects:
        if x["菜单路径"].count(">") < 2 or not x["操作步骤"]:
            problems.append(f"缺陷 {x['编号']}：菜单路径要写到三级、操作步骤要具体，人才能复现")

    def table(sel, cols):
        out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
        for r in sel:
            vals = {"模块": _path(r), **r}
            out.append("| " + " | ".join(str(vals.get(c, "")).replace("|", "／") for c in cols) + " |")
        return "\n".join(out) if sel else "（无）"

    tested = [r for r in rows if r["状态"] in ("通过", "有问题")]
    depth_ok = sum(1 for r in tested if inv.depth_num(r["实测深度"]) >= inv.depth_num(r["目标深度"]))
    lines = [f"# 上线前全量测试报告", "",
             f"> 由 `tools/coverage_report.py` 从模块清单和缺陷清单生成（{time.strftime('%Y-%m-%d %H:%M')}）。要改报告就改清单，再重新生成。", "",
             "## 一、概览", "",
             "| 项 | 数量 |", "|---|---|",
             f"| 模块（{'、'.join(ends)}） | {len(rows)} |"]
    for st in inv.STATUSES:
        lines.append(f"| {st} | {by_status.get(st, 0)} |")
    lines += [f"| 已测模块达到目标深度 | {depth_ok} / {len(tested)} |",
              f"| 缺陷 | {sum(sev.values())}（" + "、".join(f"{k}×{v}" for k, v in sorted(sev.items())) + "） |", ""]
    by_end = collections.defaultdict(collections.Counter)
    for r in rows:
        by_end[(r["端"], r["一级"])][r["状态"] or "未测"] += 1
    lines += ["### 按一级模块", "", "| 端 | 一级 | " + " | ".join(inv.STATUSES) + " |", "|---|---|" + "---|" * len(inv.STATUSES)]
    for (e, l1), cnt in sorted(by_end.items()):
        lines.append(f"| {e} | {l1} | " + " | ".join(str(cnt.get(s, 0)) for s in inv.STATUSES) + " |")
    lines += ["", "## 二、有问题的模块和缺陷", "",
              table([r for r in rows if r["状态"] == "有问题"], ["编号", "端", "模块", "实测深度", "缺陷", "备注"]), "",
              "### 缺陷明细（详见 缺陷清单.md）", ""]
    lines.append("\n".join(f"- **{x['编号']}**（{x['严重度']}，{x['状态']}）{x['端']} > {x['菜单路径']}：{x['实际']}" for x in defects) or "（无）")
    lines += ["", "## 三、需要协助（写明了已经试过什么、要什么）", "",
              table([r for r in rows if r["状态"] == "需协助"], ["编号", "端", "模块", "实测深度", "备注"]), "",
              "## 四、未测", "",
              table([r for r in rows if (r["状态"] or "未测") == "未测"], ["编号", "端", "模块", "目标深度", "备注"]), "",
              "## 五、已测（通过和有问题）", "",
              table(tested, ["编号", "端", "模块", "目标深度", "实测深度", "状态", "证据"]), "",
              "## 六、不测（人确认不测的）", "",
              table([r for r in rows if r["状态"] == "不测"], ["编号", "端", "模块", "备注"]), ""]
    if problems:
        lines += ["## 附：清单待补（交报告前先补齐）", ""] + [f"- {p}" for p in problems] + [""]
    (Path(d) / "测试报告.md").write_text("\n".join(lines), encoding="utf-8")
    return rows, by_status, defects, problems


def _rel(p):
    try:
        return Path(p).relative_to(ROOT)
    except ValueError:
        return p


def main():
    ap = argparse.ArgumentParser(description="从模块清单生成上线前全量测试报告")
    ap.add_argument("--dir", help="全量测试目录（默认 requirements/<最新日期>_上线前全量测试）")
    a = ap.parse_args()
    from common import inventory as inv
    d = inv.resolve_dir(a.dir)
    rows, by_status, defects, problems = build(d)
    print(f"模块 {len(rows)} 个：" + "，".join(f"{s} {by_status.get(s, 0)}" for s in inv.STATUSES) + f"；缺陷 {len(defects)} 条")
    print(f"报告 → {_rel(d / '测试报告.md')}")
    if problems:
        print(f"\n清单有 {len(problems)} 处待补（也写在报告最后）：")
        for p in problems[:30]:
            print("  - " + p)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

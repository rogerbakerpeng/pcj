"""一条命令造数：用 flows/ 里沉淀好的造数脚本，在指定环境造到指定阶段，只改少量表单数据。

    python tools/make_data.py --list                                           # 列出各流程和阶段
    python tools/make_data.py --env test --flow frameprotocol --stage 征集公告已发布
    python tools/make_data.py --env test --flow frameprotocol --stage 征集公告已发布 --set 预算=5000 --set 品目数=3
    python tools/make_data.py --env test --flow frameprotocol --stage 征集公告已发布 --resume   # 接着上次没造完的继续
    python tools/make_data.py --env local --flow gkzb --stage 采购公告已发布 --reuse   # 有现成能用的就借，没有再造

- 流程类写在 flows/<名称>_flow.py，约定见 flows/project_flow.py 开头的「造数脚本的写法」
- 表单数据：流程类的 DEFAULTS 是一份能跑通的默认值，--set 只覆盖要改的几项
- 进度：每走完一步，标识（计划编号、rowguid 等）写进 .runtime/datasets/<环境>/make_<流程>.json；
  --resume 读它接着走，已完成的步骤会跳过（步骤自己先查状态）
- 页面复用常驻浏览器（tools/browser_session.py），没有就临时启动；有数据库的环境同时把 db 传给流程
- 结束时列出本次新建的数据，测试环境把它贴进验证结果
"""
import argparse
import contextlib
import dataclasses
import importlib
import inspect
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _console_utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def find_flows():
    """flows/*_flow.py 里带 STAGES 的流程类：{短名: (模块名, 类)}"""
    out = {}
    for f in sorted((ROOT / "flows").glob("*_flow.py")):
        mod_name = f"flows.{f.stem}"
        try:
            mod = importlib.import_module(mod_name)
        except Exception as e:  # noqa: BLE001
            print(f"  （跳过 {f.name}：导入失败 {type(e).__name__}: {str(e)[:100]}）")
            continue
        # 只认有 reach() 的类：模块里还有 Ctx 之类的数据类时，按字母序会先取到它（2026-12-03 踩过）
        cands = [cls for _, cls in inspect.getmembers(mod, inspect.isclass)
                 if cls.__module__ == mod_name and callable(getattr(cls, "reach", None))
                 and (getattr(cls, "STAGES", None) or getattr(mod, "STAGES", None))]
        cands.sort(key=lambda c: 0 if "STAGES" in vars(c) else 1)      # 类上直接定义了 STAGES 的优先
        if cands:
            out[f.stem[:-5]] = (mod, cands[0])
    return out


def stages_of(mod, cls):
    return getattr(cls, "STAGES", None) or getattr(mod, "STAGES", [])


def parse_sets(items):
    data = {}
    for item in items or []:
        k, _, v = item.partition("=")
        try:
            data[k.strip()] = json.loads(v)
        except ValueError:
            data[k.strip()] = v
    return data


def state_file(env_name, flow):
    return ROOT / ".runtime" / "datasets" / env_name / f"make_{flow}.json"


def to_dict(ctx):
    if dataclasses.is_dataclass(ctx):
        return dataclasses.asdict(ctx)
    return dict(ctx) if isinstance(ctx, dict) else dict(vars(ctx))


def main():
    _console_utf8()
    ap = argparse.ArgumentParser(description="一条命令造数（用 flows/ 里沉淀的造数脚本）")
    ap.add_argument("--env", default=os.getenv("ZTB_ENV", "local"))
    ap.add_argument("--flow", help="流程短名，如 frameprotocol（对应 flows/frameprotocol_flow.py）")
    ap.add_argument("--stage", help="造到哪个阶段（STAGES 里的名称）")
    ap.add_argument("--set", action="append", help="覆盖表单数据，如 --set 预算=5000，可写多个")
    ap.add_argument("--resume", action="store_true", help="接着上次的进度继续")
    ap.add_argument("--reuse", action="store_true", help="先借现成可用的数据（find_existing + still_valid），借不到再造（默认总是造新的）")
    ap.add_argument("--list", action="store_true", help="列出流程和阶段")
    a = ap.parse_args()

    flows = find_flows()
    if a.list or not (a.flow and a.stage):
        print("可用的造数流程（flows/*_flow.py 中定义了 STAGES 的类）：")
        for name, (mod, cls) in flows.items():
            print(f"  {name}（{cls.__name__}）：{' → '.join(n for n, _ in stages_of(mod, cls))}")
        if not flows:
            print("  （还没有。按 flows/project_flow.py 开头「造数脚本的写法」沉淀）")
        return 0 if a.list else 2
    if a.flow not in flows:
        print(f"没有流程「{a.flow}」，已有：{list(flows)}")
        return 2
    mod, cls = flows[a.flow]
    names = [n for n, _ in stages_of(mod, cls)]
    if a.stage not in names:
        print(f"流程 {a.flow} 没有阶段「{a.stage}」，已有：{names}")
        return 2

    from common.config import get_env, load_project
    from common.probe import open_page
    env = get_env(load_project(), a.env)
    db = None
    if env.get("db"):
        from common.db import DB
        db = DB(env["db"]["url"], readonly=bool(env.get("readonly", False)))

    sf = state_file(a.env, a.flow)
    ctx = None
    if a.resume and sf.exists():
        saved = json.loads(sf.read_text(encoding="utf-8"))
        ctx = saved.get("ctx")
        print(f"接着上次的进度：{saved.get('done')}（{saved.get('time')}）")

    with contextlib.ExitStack() as stack:
        pages = {}

        def page_as(role="agent"):
            if role not in pages:
                pages[role] = stack.enter_context(open_page(a.env, role))
            return pages[role]

        def save(done, c):
            sf.parent.mkdir(parents=True, exist_ok=True)
            sf.write_text(json.dumps({"flow": a.flow, "done": done, "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                                      "ctx": to_dict(c)}, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

        flow = cls(login_as=None, db=db, env=env, page_as=page_as)
        flow.data = {**getattr(cls, "DEFAULTS", {}), **parse_sets(a.set)}
        _prev_step = flow.on_step
        last = {"done": None, "ctx": ctx}

        def on_step(step, c):
            if not str(step).endswith("（进行中）"):
                last["done"] = step
            last["ctx"] = c
            save(step, c)
            _prev_step(step, c)
        flow.on_step = on_step      # StageFlow 每走完一个阶段（或 self.checkpoint）自动调用，存进度
        started = time.time()
        if ctx is None and hasattr(flow, "checkpoint"):
            ctx = {}                # 交给流程的就是这一个字典：阶段中途失败时，已经记下的编号也能存进进度
            last["ctx"] = ctx
        try:
            if a.reuse and hasattr(flow, "obtain"):
                ctx = flow.obtain(a.stage, shared=True)
            else:
                ctx = flow.reach(a.stage, ctx=ctx) if "ctx" in inspect.signature(flow.reach).parameters else flow.reach(a.stage)
        except Exception as e:
            if isinstance(last["ctx"], dict) and last["ctx"]:
                save(f"{last['done'] or '（还没走完任何阶段）'}，下一阶段中途失败", last["ctx"])   # 失败阶段里已记下的编号也存下来
            print(f"\n✘ 造数在途中失败：{type(e).__name__}: {str(e)[:500]}")
            print(f"  已完成的进度在 {sf.relative_to(ROOT)}，修好后加 --resume 接着走；现场证据见 .runtime/failures/probe_*")
            return 1
        save(a.stage, ctx)
    print(f"\n✔ 已造到「{a.stage}」，用时 {int(time.time() - started)} 秒。本次数据：")
    print(json.dumps(to_dict(ctx), ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

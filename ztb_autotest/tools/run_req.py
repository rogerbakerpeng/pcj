"""需求自测运行器：一条命令跑完并给出失败摘要，省掉「为了看报错而重跑」。

    python tools/run_req.py --req <需求目录名> --env local              首次：跑本需求全部用例
    python tools/run_req.py --req <需求目录名> --env local --failed     只重跑上次失败、且尚未定性的用例
    python tools/run_req.py --req <需求目录名> --env local -k "018"     只跑名字含 018 的用例
    python tools/run_req.py --req <需求目录名> --classify "018=c:预期与新设计不符，待交付确认"
    python tools/run_req.py --req <需求目录名> --env local --all        最终全量（含已定性的），出报告前跑一次
    python tools/run_req.py --req <需求目录名> --status                 查看当前进度，不运行
    python tools/run_req.py --req <需求目录名> --env local --failed --fresh-data 已定标   重造指定数据集再跑（默认复用上一轮造好的）
    python tools/run_req.py --req <需求目录名> --env local --force-case "013" --reason "已找到根因：……"   连续失败 3 轮后确需再跑
    python tools/run_req.py --req <需求目录名> --env local --cleanup    出报告后清理 AUTO_ 数据和数据集缓存
    python tools/run_req.py --req <需求目录名> --env local -k "004 or 002" --repeat 3   修了偶发问题后，只把这几条连跑 3 遍确认稳定

做了什么：
  - 完整输出写入日志文件，屏幕只给摘要：每条失败用例的断言信息和位置。不需要再用 tail / grep 截取，也不需要重跑看详情
  - 记录每条用例连续失败的轮数；达到 3 轮标「停止修复」，应停下来汇报
  - 已定性的用例（c 预期待确认 / d 环境问题）后续默认不再运行，避免反复重跑已知失败
  - 因当前环境不提供外部依赖而跳过的用例单独列出，不算失败
  - **三轮即停是强制的**：连续失败 3 轮的用例，--failed / -k / 普通运行都不再执行；确需再跑必须 --force-case 并写明 --reason（记入进度）
  - 造好的数据默认跨轮复用（common/datasets.py），不清理；--fresh-data 才重造
  - 同一需求同时只能有一次运行；运行期间改了代码会提示「本轮结果可能基于旧代码」
  - 界面用例失败时给出现场证据目录（截图、页面结构、请求记录），先看证据再判断原因
  - --repeat N：确认偶发失败修好了，只把相关用例连跑 N 遍（不用全量反复跑），任一遍失败就算失败并标「偶发」
  - 按模块回归时，不属于本需求的失败（其他需求的用例）单独列出，不用逐条排查是不是本需求引起的

定性类别：c = 预期可能有误或需求未覆盖（待交付确认）；d = 环境问题；ok = 取消定性
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def _console_utf8():
    """Windows 命令行默认是 GBK，输出 ✔ ✘ 等字符会报错：改为无法显示的字符用 ? 代替，不中断。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


_console_utf8()


def _symbols():
    """命令行能显示 ✔ ✘ 就用符号，否则（如 Windows GBK 命令行）用文字。"""
    try:
        "✔✘－".encode(sys.stdout.encoding or "utf-8")
        return "✔", "✘", "－"
    except (UnicodeEncodeError, LookupError):
        return "[通过]", "[不通过]", "[提示]"


OK_MARK, BAD_MARK, INFO_MARK = _symbols()

ROOT = Path(__file__).resolve().parent.parent
MAX_ROUNDS = 3


def _state_dir(req):
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in req)[:80]
    d = ROOT / ".runtime" / "runs" / safe
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load(d):
    try:
        return json.loads((d / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"runs": 0, "tests": {}}


def _save(d, state):
    (d / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def _name(nodeid):
    return nodeid.split("::", 1)[-1]


def _classify(state, spec):
    if "=" not in spec:
        sys.exit('定性格式：--classify "<用例名关键字>=c:原因"（类别 c / d / ok）')
    key, rest = spec.split("=", 1)
    kind, _, note = rest.partition(":")
    kind = kind.strip().lower()
    if kind not in ("c", "d", "ok"):
        sys.exit("类别只能是 c（预期待确认）、d（环境问题）、ok（取消定性）")
    hit = [n for n in state["tests"] if key.strip() in n]
    if not hit:
        sys.exit(f"没有名字包含「{key}」的用例。先运行一次，或用 --status 查看用例名。")
    for n in hit:
        if kind == "ok":
            state["tests"][n].pop("class", None)
            state["tests"][n].pop("note", None)
        else:
            state["tests"][n]["class"] = kind
            state["tests"][n]["note"] = note.strip()
        print(f"已定性：{_name(n)} → {kind} {note.strip()}")


def _summary(state, last=None, log=None, stop="", own_req=None):
    tests = state["tests"]
    by = {}
    for n, t in tests.items():
        by.setdefault(t.get("outcome", "?"), []).append(n)
    open_fail = [n for n in tests if tests[n].get("outcome") in ("failed", "error") and not tests[n].get("class")]
    others = []
    if own_req:     # 按模块回归：其他需求的用例失败单列，不算本需求的未解决失败
        others = [n for n in open_fail if tests[n].get("reqs") and own_req not in tests[n]["reqs"]]
        open_fail = [n for n in open_fail if n not in others]
    classified = [n for n in tests if tests[n].get("class")]
    deferred = [n for n in by.get("skipped", []) if "环境" in tests[n].get("detail", "") or "人工" in tests[n].get("detail", "")]
    print("\n" + "=" * 20 + f" 自测摘要（第 {state['runs']} 次运行）" + "=" * 20)
    print("累计：" + "、".join(f"{k} {len(v)}" for k, v in sorted(by.items())) +
          (f"｜本次运行 {len(last)} 条" if last is not None else ""))
    if stop:
        print(f"\n【运行被中止】{stop}")
    if open_fail:
        print(f"\n未解决的失败 {len(open_fail)} 条：")
        for n in open_fail:
            t = tests[n]
            flag = "  ← 已连续失败 %d 轮：停止修复，停下来汇报" % t["rounds"] if t.get("rounds", 0) >= MAX_ROUNDS else ""
            print(f"  {BAD_MARK} {_name(n)}（第 {t.get('rounds', 1)} 轮）{flag}\n      {t.get('detail', '')}")
            if t.get("evidence"):
                print(f"      现场：{t['evidence']}（截图、页面结构、可见弹窗和遮罩、分页、请求记录）")
    if others:
        by_req = {}
        for n in others:
            by_req.setdefault("、".join(tests[n]["reqs"]), []).append(n)
        print(f"\n其他需求的用例失败 {len(others)} 条（不是本需求的用例；本需求没改到这些功能时，报告里如实列出即可，不用逐条排查）：")
        for r, ns in by_req.items():
            print(f"  需求 {r}：" + "、".join(_name(n) for n in ns[:8]) + ("……" if len(ns) > 8 else ""))
            print(f"      例：{tests[ns[0]].get('detail', '')[:200]}")
    flaky = [n for n in tests if tests[n].get("flaky")]
    if flaky:
        print(f"\n偶发（连跑中时好时坏）{len(flaky)} 条：" + "；".join(f"{_name(n)} {tests[n]['flaky']}" for n in flaky))
    if classified:
        print(f"\n已定性 {len(classified)} 条（默认不再重跑，写进自测报告）：")
        for n in classified:
            print(f"  [{tests[n]['class']}] {_name(n)}：{tests[n].get('note', '')}")
    if deferred:
        print(f"\n待其他环境执行 {len(deferred)} 条（不算失败）：")
        for n in deferred:
            print(f"  → {_name(n)}：{tests[n].get('detail', '')}")
    if last:
        slow = [(dur, n) for dur, n in sorted(((last[n]["duration"], n) for n in last), reverse=True)[:3] if dur >= 5]
        if slow:
            print("\n最慢：" + "；".join(f"{_name(n)} {dur:.0f}s" for dur, n in slow))
    if log:
        print(f"完整输出：{log}（需要堆栈时直接读这个文件，不要重跑）")
    if not open_fail and not stop:
        print("\n没有未解决的失败。" + ("" if last is None else "出报告前用 --all 做一次最终全量。"))
    return open_fail


CODE_DIRS = ("pages", "flows", "api", "ws", "testcases", "fixtures", "common", "mocks")


def _code_mtime():
    latest = 0.0
    for name in CODE_DIRS:
        for p in (ROOT / name).rglob("*.py"):
            try:
                latest = max(latest, p.stat().st_mtime)
            except OSError:
                pass
    return latest


def _cleanup(env_name):
    """出报告后清理：按 AUTO_ 前缀删本环境自动化数据，并清空数据集缓存。"""
    sys.path.insert(0, str(ROOT))
    from common.config import get_env, load_project, require
    from common.datasets import DatasetStore
    env = get_env(load_project(), env_name)
    if env.get("readonly"):
        print(f"环境 {env_name} 是只读的，不清理。")
        return 0
    if env.get("db") and env.get("cleanup", True):
        from common.db import DB
        from db.cleanup import cleanup_by_prefix
        database = DB(require(env, "db.url"))
        cleanup_by_prefix(database, env.get("data_prefix", "AUTO_"))
        database.close()
        print(f"已按前缀 {env.get('data_prefix', 'AUTO_')} 清理环境 {env_name} 的自动化数据。")
    DatasetStore(env_name).invalidate()
    print("已清空数据集缓存，下次运行会重新造数。")
    return 0


def main():
    ap = argparse.ArgumentParser(description="需求自测运行器", formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("--req", required=True, help="需求目录名（requirements/ 下的目录名）")
    ap.add_argument("--env", default=os.getenv("ZTB_ENV", "local"))
    ap.add_argument("--failed", action="store_true", help="只重跑上次失败且未定性的用例")
    ap.add_argument("--all", action="store_true", help="全量，包含已定性的用例（出报告前跑一次）")
    ap.add_argument("-k", dest="keyword", default=None, help="只跑名字匹配的用例（pytest -k）")
    ap.add_argument("--module", default=None, help="改为按模块回归（pytest --module），不记入本需求进度")
    ap.add_argument("--classify", action="append", default=[], help='定性："<关键字>=c:原因"')
    ap.add_argument("--status", action="store_true", help="只显示进度")
    ap.add_argument("--fresh-data", nargs="?", const="all", default=None, metavar="名称",
                    help="重造数据集：不带值重造全部，或写数据集名称（逗号分隔）；默认复用上一轮造好的")
    ap.add_argument("--force-case", default=None, help="连续失败 3 轮后仍要再跑的用例关键字（必须同时给 --reason）")
    ap.add_argument("--reason", default=None, help="--force-case 的理由：已找到的根因和这次的改法")
    ap.add_argument("--force-run", action="store_true", help="上一次运行异常中断、留下运行锁时使用")
    ap.add_argument("--repeat", type=int, default=1, help="连跑几遍（确认偶发失败已修好；配合 -k 或 --failed，不要用在全量上）")
    ap.add_argument("--of-req", default=None, help="按模块回归时，标出属于哪个需求（默认取 --req）")
    ap.add_argument("--cleanup", action="store_true", help="清理本环境的 AUTO_ 数据和数据集缓存（出报告后执行）")
    ap.add_argument("pytest_args", nargs="*", help="透传给 pytest 的其他参数，写在 -- 之后")
    a = ap.parse_args()

    d = _state_dir(a.req if not a.module else f"module_{a.module}")
    state = _load(d)
    if a.cleanup:
        return _cleanup(a.env)
    if a.force_case and not a.reason:
        sys.exit("--force-case 必须同时给 --reason，写明已找到的根因和这次的改法（会记入进度）。")
    for spec in a.classify:
        _classify(state, spec)
    if a.classify:
        _save(d, state)
    if a.status or (a.classify and not (a.failed or a.all or a.keyword)):
        _summary(state)
        return 0

    cmd = [sys.executable, "-m", "pytest", "-p", "tools.req_plugin", "--env", a.env, "-q", "--tb=short", "-rs"]
    cmd += ["--module", a.module] if a.module else ["--req", a.req]
    tests = state["tests"]
    # 三轮即停（强制）：连续失败 3 轮的用例不再执行，除非 --force-case 并写明理由
    stopped = [n for n, t in tests.items() if t.get("rounds", 0) >= MAX_ROUNDS and not t.get("class")]
    forced = [n for n in stopped if a.force_case and a.force_case in n]
    for n in forced:
        tests[n].setdefault("forced", []).append(f"第 {state['runs'] + 1} 次运行：{a.reason}")
        print(f"强制再跑 {_name(n)}（已连续失败 {tests[n]['rounds']} 轮），理由：{a.reason}")
    blocked = [n for n in stopped if n not in forced and not a.all]
    if a.failed:
        targets = [n for n, t in tests.items() if t.get("outcome") in ("failed", "error") and not t.get("class")
                   and n not in blocked]
        if not targets:
            if blocked:
                print(f"剩下的失败用例都已连续失败 {MAX_ROUNDS} 轮，不再自动重跑：")
                for n in blocked:
                    print(f"  {BAD_MARK} {_name(n)}：{tests[n].get('detail', '')}")
                print("请停下来汇报：写明每条的现象、已排除的原因和现场证据；"
                      "确实找到了新的根因再用 --force-case 加 --reason 跑一次。")
                return 3
            print("没有需要重跑的失败用例。")
            _summary(state)
            return 0
        cmd += targets
    for n in blocked:
        cmd += ["--deselect", n]
    if blocked:
        print(f"已跳过连续失败 {MAX_ROUNDS} 轮的用例 {len(blocked)} 条（三轮即停）：" + "、".join(_name(n) for n in blocked))
    if not a.all:
        for n, t in tests.items():
            if t.get("class"):
                cmd += ["--deselect", n]
    if a.keyword:
        cmd += ["-k", a.keyword]
    cmd += a.pytest_args

    lock = d / "running.json"
    if lock.exists() and not a.force_run:
        try:
            info = json.loads(lock.read_text(encoding="utf-8"))
        except ValueError:
            info = {}
        if time.time() - info.get("start", 0) < 6 * 3600:
            print(f"本需求已有一次运行在进行（第 {info.get('run')} 次，{info.get('started')} 开始）。"
                  "等它结束再运行，运行期间不要改代码；如果上次是异常中断，加 --force-run。")
            return 5
    state["runs"] += 1
    lock.write_text(json.dumps({"run": state["runs"], "start": time.time(),
                                "started": time.strftime("%H:%M:%S")}), encoding="utf-8")
    code_before = _code_mtime()
    log = d / f"run_{state['runs']:02d}.log"
    result_file = d / "last_result.json"
    result_file.unlink(missing_ok=True)
    env = {**os.environ, "ZTB_RESULT_FILE": str(result_file), "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    if a.fresh_data:
        env["ZTB_FRESH_DATA"] = a.fresh_data
    started = time.time()
    repeat = max(1, a.repeat)
    if repeat > 1 and not (a.keyword or a.failed):
        print("--repeat 要配合 -k 或 --failed 使用：只连跑修过的那几条，全量最后跑一次就够。")
        lock.unlink(missing_ok=True)
        state["runs"] -= 1
        return 2
    runs_data = []
    try:
        for i in range(repeat):
            with open(log, "w" if i == 0 else "a", encoding="utf-8", errors="replace") as f:
                if repeat > 1:
                    f.write(f"\n========== 第 {i + 1}/{repeat} 遍 ==========\n")
                    f.flush()
                proc = subprocess.run(cmd, cwd=ROOT, env=env, stdout=f, stderr=subprocess.STDOUT)
            if not result_file.exists():
                break                       # 没跑起来（环境未配置等）：不再连跑
            runs_data.append(json.loads(result_file.read_text(encoding="utf-8")))
            if i < repeat - 1:
                result_file.unlink(missing_ok=True)
            if repeat > 1:
                print(f"第 {i + 1}/{repeat} 遍完成。")
    finally:
        lock.unlink(missing_ok=True)
    took = time.time() - started
    if _code_mtime() > code_before:
        print("注意：本轮运行期间有代码被修改（pages/、flows/、testcases/ 等），本轮结果可能基于旧代码，以下一轮为准。"
              "以后先等运行结束再改代码。")

    if not result_file.exists():
        # 没有产生结果：通常是预检不通过（环境未配置、缺少标签、没有用例），把 pytest 的结论原样给出
        tail = [ln for ln in log.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()][-8:]
        print(f"pytest 没有运行用例（退出码 {proc.returncode}）。原因：")
        print("\n".join("  " + ln for ln in tail))
        print("这通常是环境或脚本规范问题：按提示处理，不要反复重跑。")
        state["runs"] -= 1
        _save(d, state)
        return proc.returncode or 4

    data = runs_data[-1] if runs_data else json.loads(result_file.read_text(encoding="utf-8"))
    last = dict(data["results"])
    if len(runs_data) > 1:      # 连跑：任一遍失败就算失败，并记下几遍里失败了几遍
        for n in last:
            outs = [rd["results"][n] for rd in runs_data if n in rd["results"]]
            bad = [o for o in outs if o["outcome"] in ("failed", "error")]
            if bad:
                last[n] = {**bad[-1], "duration": sum(o["duration"] for o in outs) / len(outs)}
            tests.setdefault(n, {})["flaky"] = f"{len(bad)}/{len(outs)} 遍失败" if bad and len(bad) < len(outs) else None
            if not tests[n]["flaky"]:
                tests[n].pop("flaky", None)
    for n, r in last.items():
        t = tests.setdefault(n, {})
        failed = r["outcome"] in ("failed", "error")
        t["rounds"] = (t.get("rounds", 0) + 1) if failed else 0
        t.update(outcome=r["outcome"], detail=r["detail"], duration=round(r["duration"], 1), reqs=r.get("reqs", []))
    _save(d, state)
    print(f"用时 {took:.0f} 秒。")
    own = (a.of_req or a.req) if a.module else None
    open_fail = _summary(state, last=last, log=log, stop=data.get("stop", ""), own_req=own)
    return 1 if open_fail or data.get("stop") else 0


if __name__ == "__main__":
    sys.exit(main())

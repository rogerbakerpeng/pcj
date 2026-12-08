"""造数流程基类（框架层）：「能借就借，过期就重造」做在框架里，每个项目的造数脚本继承它就自动有。

一次本地自测里，造数脚本只写了「从库里借两个现成分包」，没有重造的路：借来的分包开标时间一过，整批用例都跑不了。
所以取数据的顺序由框架固定，项目只填三样东西：

    from common.flowbase import StageFlow

    class GkzbFlow(StageFlow):
        STAGES = [("计划已审核", "plan_audited"), ("立项已提交", "project_submitted"), ..., ("采购公告已发布", "notice_published")]
        DEFAULTS = {"预算": 3000}                       # 一份能跑通的表单数据（make_data --set 只改几项）

        # ① 每个阶段怎么造（必填）：只做这一步。前面的阶段由框架按 STAGES 顺序先跑，每走完一个自动存进度
        def notice_published(self, ctx):
            if ctx.get("notice_guid"):                   # 做过就跳过（--resume、中途失败重跑时）
                return ctx
            ...页面操作（common.miniui）...
            ctx["notice_guid"] = ...                     # 保存成功后立刻记下编号，再去回读：回读失败重跑时不会再造一条
            self.checkpoint(ctx)                         # 一步里有多次保存时，每次保存后存一下进度（可选）
            ...列表页回读确认...
            return ctx

        # ② 数据还能不能用（必填，借用和复用缓存都靠它）：在、状态对、没过期、没被占用
        def still_valid(self, stage, ctx):
            if stage == "采购公告已发布":
                row = self.lookup_row("cg_zhaobiaogginfo", "rowguid", ctx["notice_guid"],
                                      list_url="/zfcg/zhaobiaogginfo/zbgg_list", match={"gonggaono": ctx["notice_no"]})
                return bool(row) and str(row["auditstatus"]) == "3" and not self.is_past(row.get("kaibiaodate"))
            return True

        # ③ 去哪找现成的（可选）：返回候选 ctx 列表，框架逐个用 still_valid 筛，第一个能用的就借
        def find_existing(self, stage):
            if stage == "采购公告已发布" and self.db is not None:
                rows = self.db.query("SELECT ... WHERE projectname LIKE 'AUTO\\_%' AND auditstatus = 3 AND kaibiaodate > NOW() ...")
                return [{"notice_guid": r["rowguid"], ...} for r in rows]
            return []

用例里：

    ctx = data_at("采购公告已发布", flow="gkzb")                # 只读用例：缓存 → 借现成 → 重造
    ctx = data_at("采购公告已发布", flow="gkzb", shared=False)  # 会改状态的用例：借一条没被占用的或重造，占用后别人不再借

取数顺序（框架固定，项目不用写）：
1. 缓存：上一轮用过的（.runtime/datasets/），still_valid 通过就用
2. 借现成：find_existing 给出的候选，still_valid 通过、且没被别的用例占用（shared=False 时）
3. 重造：reach(stage) 从头走到该阶段（已做过的步骤跳过）
每次都打印用的是哪一种，不会悄悄失败；make_data.py 默认第 3 种（造新的），加 --reuse 才先借。
"""
import datetime
import json
import time

from common.datasets import CACHE_DIR, DatasetStore, _safe


class StageFlow:
    STAGES = []          # [(阶段名, 方法名)]，按业务顺序（对应 flows/业务流程.md 的一条链）
    DEFAULTS = {}        # 一份能跑通的表单数据

    def __init__(self, login_as=None, db=None, env=None, page_as=None):
        self.login_as = login_as
        self.db = db
        self.env = env or {}
        self.page_as = page_as
        self.prefix = self.env.get("data_prefix", "AUTO_")
        self.data = dict(self.DEFAULTS)
        self.on_step = lambda step, ctx: None
        self.flow_name = type(self).__module__.rsplit(".", 1)[-1].removesuffix("_flow")

    # ---------------- 项目要填的 ----------------

    def still_valid(self, stage, ctx):
        """数据还能不能用：在、状态对、没过期（如开标时间没过）。**项目必须按阶段补全**；没补全时只看有没有标识。"""
        return bool(ctx)

    def find_existing(self, stage):
        """现成可借的候选（只找 AUTO_ 数据），返回 ctx 列表。不实现就不借、直接用缓存或重造。"""
        return []

    # ---------------- 框架提供的 ----------------

    def stage_names(self):
        return [n for n, _ in self.STAGES]

    def run_stage(self, stage, ctx=None):
        """执行一个阶段的方法，走完记进 ctx["_done"] 并存进度；已记为做完的直接跳过。
        旧写法（阶段方法里先 self.run_stage(前一阶段)）照样能用：前一阶段已做完就直接返回。"""
        names = self.stage_names()
        if stage not in names:
            raise ValueError(f"{type(self).__name__} 没有阶段「{stage}」，已有：{names}")
        ctx = ctx if ctx is not None else {}
        done = ctx.setdefault("_done", [])
        if stage in done:
            return ctx
        self._current = stage
        out = getattr(self, dict(self.STAGES)[stage])(ctx)
        if out is not None and out is not ctx:     # 方法返回了新字典：合并回同一个 ctx，失败时 make_data 能存下已有的部分
            ctx.update(out)
        if stage not in done:
            done.append(stage)
        self.on_step(stage, ctx)
        return ctx

    def reach(self, stage, ctx=None):
        """从头造到 stage：按 STAGES 顺序逐个阶段执行，每走完一个存一次进度；ctx 是上次没造完的进度时接着走。"""
        names = self.stage_names()
        if stage not in names:
            raise ValueError(f"{type(self).__name__} 没有阶段「{stage}」，已有：{names}")
        ctx = ctx if ctx is not None else {}
        for name in names[:names.index(stage) + 1]:
            ctx = self.run_stage(name, ctx)
        return ctx

    def checkpoint(self, ctx):
        """阶段中途存一次进度（如保存成功、拿到编号后），失败后 --resume 不会把已保存的再造一遍。"""
        self.on_step(f"{getattr(self, '_current', '?')}（进行中）", ctx)

    def obtain(self, stage, shared=True, store=None, reuse=True):
        """按「缓存 → 借现成 → 重造」取到某阶段的数据。shared=False 时借来或造出的数据记为占用，别的用例不再借。"""
        store = store or DatasetStore(self.env.get("_name", "local"))
        key = f"{self.flow_name}_{stage}"
        claims = _Claims(self.env.get("_name", "local"))
        if reuse and shared:
            rec = store.load(key)
            if rec is not None and self._valid(stage, rec["data"]):
                print(f"[造数] {stage}：复用上一轮的数据（{rec.get('built_at')}）")
                return rec["data"]
        if reuse:
            try:
                candidates = self.find_existing(stage) or []
            except Exception as e:  # noqa: BLE001  找现成的出错不影响重造
                print(f"[造数] {stage}：找现成数据出错（{type(e).__name__}: {str(e)[:120]}），改为重造")
                candidates = []
            in_shared = (store.load(key) or {}).get("data")
            for cand in candidates:
                if claims.taken(cand):
                    continue                # 已被会改状态的用例占用
                if not shared and cand == in_shared:
                    continue                # 只读用例正在共用的那份，不给会改状态的用例
                if self._valid(stage, cand):
                    print(f"[造数] {stage}：借用现成数据 {_brief(cand)}")
                    if shared:
                        store.save(key, cand)
                    else:
                        claims.take(cand, stage)
                    return cand
            if candidates:
                print(f"[造数] {stage}：{len(candidates)} 条现成数据都不能用（已过期、状态不对或已被占用），重造")
        started = time.time()
        ctx = self.reach(stage)
        print(f"[造数] {stage}：重新造好，用时 {int(time.time() - started)} 秒 {_brief(ctx)}")
        if shared:
            store.save(key, ctx)
        else:
            claims.take(ctx, stage)
        return ctx

    def _valid(self, stage, ctx):
        try:
            return bool(self.still_valid(stage, ctx))
        except Exception as e:  # noqa: BLE001  校验出错按不能用处理
            print(f"[造数] {stage}：校验 {_brief(ctx)} 出错（{type(e).__name__}: {str(e)[:120]}），按不能用处理")
            return False

    # ---------------- 写 still_valid / find_existing 常用的 ----------------

    def lookup_row(self, table=None, key=None, value=None, list_url=None, match=None, base_url=None, role="agent"):
        """查一行数据：有数据库查库（table/key/value）；没有数据库（测试环境）从列表页回读（list_url/match）。查不到返回 None。"""
        if self.db is not None and table:
            return self.db.query_one(f"SELECT * FROM {table} WHERE {key} = :v", v=value)
        if list_url and self.page_as:
            from common import miniui
            base = base_url or (self.env.get("trade") or {}).get("base_url", "")
            try:
                return miniui.wait_row(self.page_as(role), base.rstrip("/") + "/" + list_url.lstrip("/"), match, timeout=20)
            except TimeoutError:
                return None
        return None

    @staticmethod
    def is_past(value, margin_hours=1):
        """时间是否已过（或离现在不到 margin_hours 小时）：开标时间、截止时间快到的数据不借，免得用到一半过期。"""
        if not value:
            return False
        if isinstance(value, str):
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                try:
                    value = datetime.datetime.strptime(value[:19], fmt)
                    break
                except ValueError:
                    continue
            else:
                return False
        if isinstance(value, datetime.date) and not isinstance(value, datetime.datetime):
            value = datetime.datetime.combine(value, datetime.time())
        return value <= datetime.datetime.now() + datetime.timedelta(hours=margin_hours)


class _Claims:
    """会改状态的用例借走的数据记一笔，别的用例不再借（同一环境内）。--cleanup 时一起清掉。"""

    def __init__(self, env_name):
        self.path = CACHE_DIR / _safe(env_name) / "_claims.json"

    def _load(self):
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _id(self, ctx):
        return json.dumps(ctx, sort_keys=True, ensure_ascii=False, default=str)

    def taken(self, ctx):
        return self._id(ctx) in self._load()

    def take(self, ctx, stage):
        data = self._load()
        data[self._id(ctx)] = {"stage": stage, "at": datetime.datetime.now().isoformat(timespec="seconds")}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _brief(ctx):
    if isinstance(ctx, dict):
        keys = [k for k in ctx if any(s in k.lower() for s in ("no", "name", "guid", "id"))][:3]
        return "（" + "，".join(f"{k}={str(ctx[k])[:24]}" for k in keys) + "）" if keys else ""
    return ""


def find_flow(name):
    """按短名找 flows/<name>_flow.py 里继承 StageFlow 的类（data_at、make_data.py 用）。"""
    import importlib
    import inspect
    mod = importlib.import_module(f"flows.{name}_flow")
    for _, cls in inspect.getmembers(mod, inspect.isclass):
        if cls.__module__ == mod.__name__ and issubclass(cls, StageFlow) and cls is not StageFlow:
            return cls
    raise LookupError(f"flows/{name}_flow.py 里没有继承 common.flowbase.StageFlow 的流程类")

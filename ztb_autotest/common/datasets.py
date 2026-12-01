"""造好的测试数据跨轮复用：一次自测要跑很多轮，前置数据只造一次。

一次试点中，用例需要 8 类框架协议数据集，每类都要走 30～40 分钟的页面链路；
「只重跑失败的」也会把数据重造一遍，32 轮下来大部分时间花在重复造数上。

    store = DatasetStore("local")
    data = store.get("已定标_封闭式", build=lambda: flow.reach("已定标"), valid=lambda d: flow.still_valid(d))

- 第一次：调用 build() 造数，结果（只存编号、主键这类标识，不存口令）写到 .runtime/datasets/<环境>/<名称>.json
- 之后的轮次：先用 valid(data) 检查数据还在、状态还对，通过就直接复用；不通过才重造
- 强制重造：环境变量 ZTB_FRESH_DATA=all 或 ZTB_FRESH_DATA=名称1,名称2（run_req.py --fresh-data 会设置它）
- 复用的数据集是**只读**的：会改状态的用例（提交、审核、删除）用 clone_rows 复制一份自己的，不要直接改共用的那份

清理：自测过程中不清理，避免下一轮又要重造；出报告后执行 python tools/run_req.py --req <需求> --cleanup，一起清掉 AUTO_ 数据和缓存。
"""
import datetime
import json
import os
import re
import uuid
from dataclasses import asdict, is_dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / ".runtime" / "datasets"


def _safe(name):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(name)).strip("_")[:80] or "dataset"


def _fresh_names():
    raw = os.getenv("ZTB_FRESH_DATA", "")
    return {n.strip() for n in raw.split(",") if n.strip()}


class DatasetStore:
    def __init__(self, env_name):
        self.env_name = env_name
        self.dir = CACHE_DIR / _safe(env_name)

    def _path(self, name):
        return self.dir / f"{_safe(name)}.json"

    def load(self, name):
        try:
            return json.loads(self._path(name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def save(self, name, data):
        self.dir.mkdir(parents=True, exist_ok=True)
        if is_dataclass(data):
            data = {"__dataclass__": f"{type(data).__module__}.{type(data).__qualname__}", **asdict(data)}
        record = {"name": name, "built_at": datetime.datetime.now().isoformat(timespec="seconds"), "data": data}
        self._path(name).write_text(json.dumps(record, ensure_ascii=False, indent=1, default=str), encoding="utf-8")

    def invalidate(self, name=None):
        """删除缓存记录（不删数据库里的数据）。name 为空时删除本环境全部记录。"""
        targets = [self._path(name)] if name else list(self.dir.glob("*.json"))
        for p in targets:
            p.unlink(missing_ok=True)

    def get(self, name, build, valid=None, fresh=False):
        """取数据集：缓存有效就复用，否则调用 build() 重造并记下来。"""
        fresh = fresh or "all" in _fresh_names() or name in _fresh_names()
        rec = None if fresh else self.load(name)
        if rec is not None:
            data = _restore(rec["data"])
            ok = True
            if valid is not None:
                try:
                    ok = bool(valid(data))
                except Exception as e:  # noqa: BLE001  校验本身出错按失效处理，重造
                    print(f"[数据集] {name}：复用前校验出错（{type(e).__name__}: {e}），重造")
                    ok = False
            if ok:
                print(f"[数据集] 复用 {name}（造于 {rec.get('built_at')}）")
                return data
            print(f"[数据集] {name} 已失效（数据被删或状态已变），重造")
        data = build()
        self.save(name, data)
        print(f"[数据集] 新造 {name}，已记录，下一轮直接复用")
        return data


def _restore(data):
    """把记录还原成原来的 dataclass（如 SectionContext）；还原不了就返回字典。"""
    if isinstance(data, dict) and "__dataclass__" in data:
        mod, _, cls = data["__dataclass__"].rpartition(".")
        fields = {k: v for k, v in data.items() if k != "__dataclass__"}
        try:
            import importlib
            return getattr(importlib.import_module(mod), cls)(**fields)
        except Exception:  # noqa: BLE001
            return fields
    return data


def clone_rows(db, table, where, overrides=None, key="rowguid", **params):
    """把一份造好的数据按行复制出新的一份，给会改状态的用例单独用（比重新走页面造数快得多）。

        new_keys = clone_rows(db, "cg_zbfile", "rowguid = :g", {"projectname": "AUTO_副本"}, g=src_guid)

    - 主键（key）自动换成新的 uuid；overrides 改写指定列（如关联到新的主表行）
    - overrides 里的列名必须真实存在（不区分大小写），写错直接报错并列出可用列——不会静默不生效
    - 走框架的 DB，受写保护约束（只读环境、无 WHERE 的修改都会被拦截）
    返回新行的主键列表，按原行顺序。子表要一起复制时，按主表→子表的顺序多次调用，用 overrides 指向新主键。
    """
    rows = db.query(f"SELECT * FROM {table} WHERE {where}", **params)
    if not rows:
        raise ValueError(f"clone_rows：{table} 中没有满足条件的行（{where}），无法复制")
    cols = {c.lower(): c for c in rows[0].keys()}
    if key.lower() not in cols:
        raise ValueError(f"clone_rows：{table} 没有主键列 {key}；可用列：{', '.join(rows[0].keys())}")
    fixed = {}
    for k, v in (overrides or {}).items():
        real = cols.get(k.lower())
        if real is None:
            near = [c for c in rows[0].keys() if k.lower()[:4] in c.lower()]
            raise ValueError(f"clone_rows：{table} 没有列「{k}」" + (f"，是不是：{', '.join(near)}" if near else "")
                             + f"。可用列：{', '.join(rows[0].keys())}")
        fixed[real] = v
    real_key = cols[key.lower()]
    new_keys = []
    for row in rows:
        values = dict(row)
        values[real_key] = str(uuid.uuid4())
        values.update(fixed)
        names = list(values)
        db.execute(f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join(':c' + str(i) for i in range(len(names)))})",
                   **{f"c{i}": values[n] for i, n in enumerate(names)})
        new_keys.append(values[real_key])
    return new_keys

"""上线前全量测试的「模块清单」和「缺陷清单」读写（markdown 表格）。

模块清单就是测试进度：一行一个模块，测完一行改一行；报告由 tools/coverage_report.py 从清单生成。
目录约定：requirements/<日期>_上线前全量测试/{模块清单.md, 缺陷清单.md, 测试报告.md, 截图/}
"""
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MODULE_COLS = ["编号", "端", "一级", "二级", "三级", "页面地址", "页面按钮", "目标深度", "实测深度", "状态", "证据", "缺陷", "备注"]
DEFECT_COLS = ["编号", "严重度", "端", "菜单路径", "操作步骤", "测试数据", "预期（依据）", "实际", "证据", "状态"]
STATUSES = ["未测", "通过", "有问题", "需协助", "不测"]
DEPTHS = {"L0": "打开", "L1": "查询", "L2": "写入", "L3": "业务闭环"}

MODULE_HEAD = """# 模块清单（上线前全量测试）

> 这张表就是测试进度：**每测完一个模块，就改这一行**（实测深度、状态、证据、缺陷、备注），会话中断或压缩后从这里接着做。
> 初稿由 `ztb tools/module_inventory.py` 照真实页面点出来，AI 看截图补漏（首页卡片、页签、图标入口），人确认后开始测。
> 深度：L0 打开、L1 查询筛选、L2 写入（新增/修改/删除自己的 AUTO_ 数据）、L3 业务闭环（提交 → 审核 → 生效，含工作流）。
> 状态：未测 / 通过 / 有问题 / 需协助 / 不测。「需协助」「不测」和「实测深度低于目标」都要在备注写原因（需协助还要写「已试：…」）。
> 报告：`ztb tools/coverage_report.py --dir <本目录>`，不要手写报告。

"""

DEFECT_HEAD = """# 缺陷清单（上线前全量测试）

> 每条都要能让人照着复现：菜单路径写到三级（端 > 一级 > 二级 > 三级 > 按钮），操作步骤写具体输入，测试数据写编号，
> 预期写依据（源码位置、页面提示、同类功能做法），证据写截图和接口返回的路径。严重度：S1 阻断 / S2 主要功能错 / S3 次要 / S4 体验。
> 状态：待确认 / 已确认 / 不是缺陷 / 已修复。

"""


def default_dir(name="上线前全量测试"):
    req = ROOT / "requirements"
    found = sorted(req.glob(f"*_{name}"))
    return found[-1] if found else req / f"{time.strftime('%Y%m%d')}_{name}"


def resolve_dir(d):
    if not d:
        return default_dir()
    p = Path(d)
    if not p.is_absolute():
        p = (ROOT / p) if (ROOT / p).exists() or str(d).startswith("requirements") else ROOT / "requirements" / d
    return p


def _split(line):
    return [c.strip() for c in line.strip().strip("|").split("|")]


def read_table(path, cols):
    """读文件里第一张表头含「编号」的 markdown 表，返回 (表前文字, 行字典列表, 表后文字)。"""
    path = Path(path)
    if not path.exists():
        return None, [], ""
    lines = path.read_text(encoding="utf-8").splitlines()
    start = next((i for i, ln in enumerate(lines) if ln.strip().startswith("|") and "编号" in ln), None)
    if start is None:
        return "\n".join(lines) + "\n", [], ""
    header = _split(lines[start])
    rows, i = [], start + 2
    while i < len(lines) and lines[i].strip().startswith("|"):
        cells = _split(lines[i])
        cells += [""] * (len(header) - len(cells))
        row = {h: cells[k] for k, h in enumerate(header)}
        for c in cols:
            row.setdefault(c, "")
        rows.append(row)
        i += 1
    return "\n".join(lines[:start]) + "\n", rows, "\n".join(lines[i:])


def write_table(path, head, rows, cols, tail=""):
    def cell(v):
        return str(v or "").replace("|", "／").replace("\n", " ").strip()
    out = [head.rstrip("\n") + "\n" if head else "",
           "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(cell(r.get(c, "")) for c in cols) + " |" for r in rows]
    text = "\n".join(out) + "\n" + (tail.strip() + "\n" if tail and tail.strip() else "")
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(text, encoding="utf-8")


def load_modules(d):
    head, rows, tail = read_table(Path(d) / "模块清单.md", MODULE_COLS)
    return head or MODULE_HEAD, rows, tail


def save_modules(d, head, rows, tail=""):
    write_table(Path(d) / "模块清单.md", head, rows, MODULE_COLS, tail)


def load_defects(d):
    head, rows, tail = read_table(Path(d) / "缺陷清单.md", DEFECT_COLS)
    return head or DEFECT_HEAD, rows, tail


def key(row):
    return (row.get("端", ""), row.get("一级", ""), row.get("二级", ""), row.get("三级", ""))


def next_id(rows):
    nums = [int(m.group(1)) for r in rows if (m := re.match(r"M(\d+)", r.get("编号", "")))]
    return f"M{(max(nums) + 1) if nums else 1:03d}"


def depth_num(v):
    m = re.search(r"L(\d)", v or "")
    return int(m.group(1)) if m else -1


def guess_depth(buttons):
    """按页面按钮猜目标深度：有提交/审核类 → L3；有新增/修改类 → L2；否则 L1。"""
    text = " ".join(buttons or [])
    if re.search(r"提交|送审|审核|审批|办理|签章|签署|发布|上报|抽取|备案|退回|撤回", text):
        return "L3"
    if re.search(r"新增|添加|新建|修改|编辑|保存|删除|导入|登记|申请|上传|录入", text):
        return "L2"
    return "L1"

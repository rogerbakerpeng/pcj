"""初始化配置：把「初始化配置.txt」里填的内容填进 project.yaml，密码存到 .env。

    python tools/init_config.py            # 第一次执行：生成 初始化配置.txt，填好后再执行一次
    python tools/init_config.py --dry-run  # 只显示会改什么，不改文件

- 源码路径、地址、用户名 → project.yaml（保留原有注释）
- 密码 → .env，变量名按环境区分（ZTB_PWD_LOCAL_AGENT、ZTB_PWD_TEST_AGENT、ZTB_DB_PWD）；project.yaml 里只写变量名
- 「[业务流程]」一节 → flows/业务流程.md（按链合并，不覆盖 AI 在行尾加的更正标注）
- 执行成功后清空 初始化配置.txt 里的密码；留空的项不改动已有配置，所以可以随时补填再执行
- 本脚本由人执行：AI 不读 初始化配置.txt 和 .env
"""
import argparse
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CONFIG_TXT = ROOT / "初始化配置.txt"
TEMPLATE = ROOT / "docs" / "模板" / "初始化配置模板.txt"
PROJECT = ROOT / "project.yaml"
DOTENV = ROOT / ".env"

ROLES = {"招标代理": "agent", "招标人": "tenderer", "监管": "supervisor",
         "投标人1": "bidder_1", "投标人2": "bidder_2", "投标人3": "bidder_3",
         "企业未认证": "enterprise_l0", "企业一级认证": "enterprise_l1", "企业二级认证": "enterprise_l2",
         "自然人未认证": "person_l0", "自然人一级认证": "person_l1", "自然人二级认证": "person_l2"}
ENVS = {"本地开发环境": "local", "测试环境": "test"}
DB_DRIVERS = {"mysql": "mysql+pymysql", "oracle": "oracle+oracledb", "sqlserver": "mssql+pymssql"}


def _console_utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


# ---------------- 读 初始化配置.txt ----------------

def parse_txt(text):
    data, section = {}, None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"^\[(.+)\]$", line)
        if m:
            section = m.group(1).strip()
            data.setdefault(section, {})
            continue
        if "=" in line and section:
            k, v = line.split("=", 1)
            data[section][k.strip()] = v.strip()
    return data


FLOW_MD = ROOT / "flows" / "业务流程.md"
FLOW_STEP = re.compile(r"^\+?\s*\d+(\.\d+)?\s*[.、．]\s*[^｜|]+([｜|].*)?$")


def parse_flow_section(text):
    """取「[业务流程]」一节的原文：{链名: [步骤行]}，以及格式提醒。# 开头的是说明和示例，跳过。"""
    chains, warns, cur, inside = {}, [], None, False
    for raw in text.splitlines():
        s = raw.strip()
        if re.match(r"^\[(.+)\]$", s):
            inside = s == "[业务流程]"
            continue
        if not inside or not s or s.startswith("#"):
            continue
        m = re.match(r"^=+\s*(.+?)\s*=+$", s) or re.match(r"^##\s*(.+)$", s)
        if m:
            cur = m.group(1).strip()
            chains.setdefault(cur, [])
            continue
        if cur is None:
            warns.append(f"业务流程：这一行不在任何「== 链名 ==」下面，忽略：{s}")
            continue
        s = s.replace("|", "｜")
        if not FLOW_STEP.match(s):
            warns.append(f"业务流程「{cur}」：这一行不是「序号. 步骤名｜谁做｜说明」格式，照原样保留：{s}")
        chains[cur].append(s)
    return chains, warns


def _base(line):
    """去掉 AI 标注（← 之后）后的人写内容，用来比对。"""
    return line.split("←", 1)[0].rstrip()


def merge_flow_md(chains, dry):
    """把链合并进 flows/业务流程.md：新链追加；已有的链人写内容没变就不动；变了就按新内容替换，
    人写内容没变的行保留 AI 标注，被改掉的行上的标注列出来提醒。返回 (changes, warns)。"""
    changes, warns = [], []
    if not chains:
        return changes, warns
    md = FLOW_MD.read_text(encoding="utf-8") if FLOW_MD.exists() else "# 业务流程清单\n"
    parts = re.split(r"(?m)^(## .+)$", md)
    head, blocks = parts[0], {}
    order = []
    for i in range(1, len(parts), 2):
        name = parts[i][3:].strip()
        body = [ln for ln in parts[i + 1].splitlines() if ln.strip()]
        blocks[name] = body
        order.append(name)
    for name, lines in chains.items():
        if name == "角色对照":
            continue
        if name not in blocks:
            blocks[name] = lines
            order.append(name)
            changes.append(f"业务流程：新增业务链「{name}」（{len(lines)} 步）→ flows/业务流程.md")
            continue
        old = blocks[name]
        old_steps = [ln for ln in old if not ln.lstrip().startswith("+")]
        if [_base(x) for x in old_steps] == [_base(x) for x in lines]:
            continue
        notes = {_base(x): x for x in old}
        added, prev = {}, None              # AI 插入的「+」行，跟在它原来前面那一行后面
        for x in old:
            if x.lstrip().startswith("+"):
                added.setdefault(prev, []).append(x)
            else:
                prev = _base(x)
        merged = list(added.pop(None, []))
        for ln in lines:
            merged.append(notes.get(ln, ln))
            merged += added.pop(_base(ln), [])
        merged += [x for rest in added.values() for x in rest]    # 前面那行被人改掉了，放到链尾
        lost = [x for x in old if "←" in x and _base(x) not in {_base(y) for y in lines} and not x.lstrip().startswith("+")]
        blocks[name] = merged
        changes.append(f"业务流程：更新业务链「{name}」→ flows/业务流程.md")
        for x in lost:
            warns.append(f"业务流程「{name}」：这一行被你改掉了，上面 AI 的标注一并去掉，请确认：{x}")
    out = head.rstrip("\n") + "\n"
    for name in order:
        out += f"\n## {name}\n\n" + "\n".join(blocks[name]) + "\n"
    if not dry and changes:
        FLOW_MD.parent.mkdir(parents=True, exist_ok=True)
        FLOW_MD.write_text(out, encoding="utf-8")
    return changes, warns


def split_account(value):
    """「用户名 / 密码」→ (用户名, 密码)。密码里本身含 / 时，只按第一个 / 分开。"""
    if not value:
        return "", ""
    if "/" not in value:
        return value.strip(), ""
    user, pwd = value.split("/", 1)
    return user.strip(), pwd.strip()


def norm_path(p):
    return p.strip().strip('"').replace("\\", "/") if p else p


# ---------------- 按行修改 project.yaml（保留注释） ----------------

KEY_RE = re.compile(r"^(\s*)([A-Za-z_][\w-]*)\s*:(.*)$")


def _split_value_comment(rest):
    """把「 value   # 注释」拆开；引号里的 # 不算注释。"""
    in_q, q = False, ""
    for i, ch in enumerate(rest):
        if ch in "\"'":
            if not in_q:
                in_q, q = True, ch
            elif ch == q:
                in_q = False
        elif ch == "#" and not in_q and (i == 0 or rest[i - 1] in " \t"):
            return rest[:i], rest[i:]
    return rest, ""


def _yaml_scalar(v):
    if v == "" or re.search(r"[:#{}\[\],&*!|>'\"%@`]", v) or v.strip() != v:
        return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return v


def _with_comment(line, value):
    """把这一行的值换成 value，行尾注释保留在原来的列上（放不下时空两格）。"""
    m = KEY_RE.match(line)
    _, comment = _split_value_comment(m.group(3))
    new = f"{m.group(1)}{m.group(2)}: {value}"
    if comment:
        col = line.index(comment)
        new = new.ljust(col) if len(new) < col else new + "  "
        new += comment
    return new


def find_key(lines, path):
    """按缩进找 path（如 envs.test.trade.base_url）所在行号；找不到返回 None。跳过注释行。"""
    stack = []
    for i, line in enumerate(lines):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = KEY_RE.match(line)
        if not m:
            continue
        indent = len(m.group(1))
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, m.group(2)))
        if [k for _, k in stack] == path:
            return i
    return None


def set_scalar(lines, dotted, value):
    """把已有的键改成 value；键不存在时，在父键下面补一行。返回是否改动。"""
    path = dotted.split(".")
    i = find_key(lines, path)
    if i is not None:
        new = _with_comment(lines[i], f"{_yaml_scalar(value)}")
        changed = lines[i] != new
        lines[i] = new
        return changed
    return insert_child(lines, path[:-1], f"{path[-1]}: {_yaml_scalar(value)}")


def insert_child(lines, parent_path, text):
    p = find_key(lines, parent_path) if parent_path else None
    if parent_path and p is None:
        insert_child(lines, parent_path[:-1], f"{parent_path[-1]}:")
        p = find_key(lines, parent_path)
    pm = KEY_RE.match(lines[p])
    indent = len(pm.group(1)) + 2
    # 父键是内联的空映射（如 accounts: {}），改成块写法
    val, comment = _split_value_comment(pm.group(3))
    if val.strip() in ("{}", "[]"):
        lines[p] = f"{pm.group(1)}{pm.group(2)}:" + (f"  {comment}" if comment else "")
    last, end = p, p + 1
    while end < len(lines):
        ln = lines[end]
        if ln.strip() and not ln.lstrip().startswith("#"):
            if len(ln) - len(ln.lstrip()) < indent:
                break
            last = end
        end += 1
    lines.insert(last + 1, " " * indent + text)
    return True


def set_account(lines, env, role, username, pwd_var):
    """accounts 下的角色：已有内联写法 {username: x, password: y} 就改它；没有就新增一行。"""
    path = ["envs", env, "accounts", role]
    i = find_key(lines, path)
    value = f'{{username: {_yaml_scalar(username)}, password: "${{{pwd_var}}}"}}'
    if i is not None:
        new = _with_comment(lines[i], value)
        changed = lines[i] != new
        lines[i] = new
        return changed
    return insert_child(lines, ["envs", env, "accounts"], f"{role}: {value}")


def ensure_local_env(lines):
    """模板里 local 一节是注释掉的：取消注释启用它。已经启用的不动。"""
    if find_key(lines, ["envs", "local"]) is not None:
        return False
    start = next((i for i, ln in enumerate(lines) if re.match(r"^\s*#\s*local:\s*$", ln)), None)
    if start is None:
        insert_child(lines, ["envs"], "local:")
        return True
    base = lines[start].index("#")
    i = start
    while i < len(lines) and lines[i].strip().startswith("#") and lines[i].index("#") == base:
        body = lines[i][base + 1:]
        lines[i] = " " * base + (body[1:] if body.startswith(" ") else body)
        i += 1
    return True


# ---------------- .env ----------------

def update_dotenv(values, dry):
    lines = DOTENV.read_text(encoding="utf-8").splitlines() if DOTENV.exists() else []
    done = set()
    for idx, ln in enumerate(lines):
        k = ln.split("=", 1)[0].strip() if "=" in ln and not ln.lstrip().startswith("#") else None
        if k in values:
            lines[idx] = f"{k}={values[k]}"
            done.add(k)
    for k, v in values.items():
        if k not in done:
            lines.append(f"{k}={v}")
    if not dry and values:
        DOTENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def clear_passwords_in_txt(text):
    """把 初始化配置.txt 里的密码清空（账号保留用户名），避免明文留在文件里。"""
    out, section = [], None
    for raw in text.splitlines():
        s = raw.strip()
        m = re.match(r"^\[(.+)\]$", s)
        if m:
            section = m.group(1).strip()
        elif "=" in s and not s.startswith("#"):
            k, v = s.split("=", 1)
            k = k.strip()
            if k == "数据库密码" and v.strip():
                raw = raw.split("=", 1)[0] + "="
            elif k in ROLES and "/" in v:
                user, pwd = split_account(v.strip())
                if pwd:
                    raw = raw.split("=", 1)[0] + f"= {user} /"
        out.append(raw)
    return "\n".join(out) + "\n"


# ---------------- 主流程 ----------------

def build(data, lines):
    changes, secrets, warns = [], {}, []

    def put(path, value, label):
        if value and set_scalar(lines, path, value):
            changes.append(f"{label} → project.yaml {path}")

    proj = data.get("项目", {})
    put("name", proj.get("项目名称"), "项目名称")
    if proj.get("系统"):
        systems = [s.strip() for s in re.split(r"[,，\s]+", proj["系统"]) if s.strip()]
        bad = [s for s in systems if s not in ("trade", "ywtb")]
        if bad:
            warns.append(f"系统只能填 trade / ywtb，忽略：{bad}")
        systems = [s for s in systems if s in ("trade", "ywtb")]
        if systems:
            i = find_key(lines, ["systems"])
            new = f"systems: [{', '.join(systems)}]"
            if i is not None and lines[i] != new:
                lines[i] = new
                changes.append("系统 → project.yaml systems")
    src = norm_path(proj.get("源码路径"))
    if src:
        i = find_key(lines, ["source_repos"])
        j = next((k for k in range(i + 1, len(lines)) if re.match(r"^\s*(-\s*)?path\s*:", lines[k])), None) if i is not None else None
        if j is not None:
            m = re.match(r"^(\s*(?:-\s*)?path\s*:)(.*)$", lines[j])
            _, comment = _split_value_comment(m.group(2))
            new = f"{m.group(1)} {_yaml_scalar(src)}" + (f"  {comment}" if comment else "")
            if lines[j] != new:
                lines[j] = new
                changes.append("源码路径 → project.yaml source_repos.path")
        full = (ROOT / src) if not Path(src).is_absolute() and not re.match(r"^[A-Za-z]:/", src) else Path(src)
        if not full.exists():
            warns.append(f"源码路径在本机找不到：{src}（如果脚本不在这台电脑上运行可以忽略）")
        name_line = next((k for k in range(i + 1, j) if re.match(r"^\s*-\s*name\s*:", lines[k])), None) if j else None
        if name_line is not None and "TODO" in lines[name_line]:
            lines[name_line] = re.sub(r"(name\s*:).*$", r"\1 " + _yaml_scalar(Path(src).name), lines[name_line])
    if proj.get("项目类型") in ("custom", "product"):
        put("code_knowledge.type", proj["项目类型"], "项目类型")
    elif proj.get("项目类型"):
        warns.append("项目类型只能填 custom / product")
    put("code_knowledge.product.source_path", norm_path(proj.get("产品源码路径")), "产品源码路径")

    for cn, env in ENVS.items():
        sec = data.get(cn, {})
        has_any = any(v for k, v in sec.items() if k not in ("登录方式", "数据库类型", "共用开发库"))
        if not has_any:
            continue
        if env == "local" and ensure_local_env(lines):
            changes.append("启用 project.yaml 中的本地环境 local")
        put(f"envs.{env}.trade.base_url", sec.get("交易系统地址"), f"{cn}地址")
        login = sec.get("登录方式")
        if login in ("form", "sso"):
            default = "form"
            if login != default or find_key(lines, ["envs", env, "ui", "login"]) is not None:
                put(f"envs.{env}.ui.login", login, f"{cn}登录方式")
        if env == "local" and sec.get("数据库地址"):
            driver = DB_DRIVERS.get((sec.get("数据库类型") or "mysql").lower())
            if not driver:
                warns.append("数据库类型只能填 mysql / oracle / sqlserver")
            else:
                user = sec.get("数据库用户名") or "TODO"
                put("envs.local.db.url", f"{driver}://{user}:${{ZTB_DB_PWD}}@{sec['数据库地址']}", "本地数据库")
                if sec.get("数据库密码"):
                    secrets["ZTB_DB_PWD"] = sec["数据库密码"]
        if env == "local" and sec.get("共用开发库"):
            put("envs.local.readonly", "true" if sec["共用开发库"] in ("是", "true", "yes", "Y", "y") else "false", "共用开发库")
        for cn_role, role in ROLES.items():
            user, pwd = split_account(sec.get(cn_role, ""))
            if not user:
                continue
            var = f"ZTB_PWD_{env.upper()}_{role.upper()}"
            if set_account(lines, env, role, user, var):
                changes.append(f"{cn}{cn_role}账号 → project.yaml envs.{env}.accounts.{role}")
            if pwd:
                secrets[var] = pwd
    return changes, secrets, warns


def main():
    _console_utf8()
    ap = argparse.ArgumentParser(description="把 初始化配置.txt 填进 project.yaml 和 .env")
    ap.add_argument("--dry-run", action="store_true", help="只显示会改什么")
    a = ap.parse_args()
    if not CONFIG_TXT.exists():
        shutil.copy(TEMPLATE, CONFIG_TXT)
        print(f"已生成 {CONFIG_TXT.name}。请用记事本打开填写，保存后再执行一次：python tools/init_config.py")
        return 0
    text = CONFIG_TXT.read_text(encoding="utf-8-sig")
    data = parse_txt(text)
    lines = PROJECT.read_text(encoding="utf-8").splitlines()
    changes, secrets, warns = build(data, lines)
    chains, fwarns = parse_flow_section(text)
    fchanges, fwarns2 = merge_flow_md(chains, a.dry_run)
    changes += fchanges
    warns += fwarns + fwarns2

    print("初始化配置" + ("（预览，不改文件）" if a.dry_run else "") + "\n")
    for c in changes:
        print(f"  写入：{c}")
    for k in secrets:
        print(f"  密码：存到 .env 的 {k}")
    for w in warns:
        print(f"  注意：{w}")
    if not changes and not secrets:
        print("  没有要写入的内容（留空的项不会改动已有配置）")
        return 0
    if a.dry_run:
        return 0

    new_text = "\n".join(lines) + "\n"
    if new_text == PROJECT.read_text(encoding="utf-8") and not secrets:
        print("\n业务流程已写入 flows/业务流程.md。")
        return 0
    import yaml
    try:
        yaml.safe_load(new_text)
    except yaml.YAMLError as e:
        print(f"\n写入后 project.yaml 格式有误，已放弃写入，原文件未改动：{e}")
        return 1
    (ROOT / ".runtime").mkdir(exist_ok=True)
    shutil.copy(PROJECT, ROOT / ".runtime" / "project.yaml.bak")
    PROJECT.write_text(new_text, encoding="utf-8")
    update_dotenv(secrets, False)
    if secrets:
        CONFIG_TXT.write_text(clear_passwords_in_txt(text), encoding="utf-8")
        print(f"\n密码已存到 .env，{CONFIG_TXT.name} 里的密码已清空（用户名保留，以后补填可再次执行）。")
    print("\n下一步：python tools/preflight.py --pick-env   确认哪个环境可用")
    return 0


if __name__ == "__main__":
    sys.exit(main())

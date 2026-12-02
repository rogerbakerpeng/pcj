"""数据库访问：造数、结果校验、清理。内置写保护，防止自动化误改业务数据。

写保护（execute 时检查，query 不受限）：
  1. 只读环境（project.yaml 中 envs.<环境>.readonly: true）禁止任何写操作
  2. 任何环境都禁止 DROP / TRUNCATE / ALTER 等结构变更——表结构变更由研发手工执行迁移脚本
  3. UPDATE / DELETE 必须带 WHERE，禁止整表修改
"""
import re


class WriteBlocked(Exception):
    """被写保护拦截的 SQL。不要绕过：换成只操作自己造的数据，或请用户确认后手工执行。"""


_FORBIDDEN = re.compile(r"^\s*(drop|truncate|alter|create|rename|grant|revoke)\b", re.I)
_NEEDS_WHERE = re.compile(r"^\s*(update|delete)\b", re.I)
_COMMENT = re.compile(r"(--[^\n]*|/\*.*?\*/)", re.S)


def check_write(sql, readonly=False):
    """检查一条写 SQL 是否允许执行，不允许时抛 WriteBlocked。"""
    clean = _COMMENT.sub(" ", sql)
    statements = [s for s in clean.split(";") if s.strip()]
    for s in statements:
        head = s.strip().split(None, 1)[0].upper() if s.strip() else ""
        if readonly:
            raise WriteBlocked(f"当前环境只读（readonly: true），禁止执行 {head}。共用环境不写库：需要数据就走页面造数（新建 AUTO_ 数据），结果从页面或接口核对。")
        if _FORBIDDEN.match(s):
            raise WriteBlocked(f"禁止通过自动化执行 {head}。表结构变更由研发确认后手工执行迁移脚本。")
        if _NEEDS_WHERE.match(s) and not re.search(r"\bwhere\b", s, re.I):
            raise WriteBlocked(f"{head} 必须带 WHERE 条件，禁止整表修改。")


class DB:
    def __init__(self, url, readonly=False):
        from sqlalchemy import create_engine
        self.readonly = readonly
        # 连接超时 10 秒，数据库不通时尽快失败
        connect_args = {"connect_timeout": 10} if url.startswith(("mysql", "postgresql")) else {}
        self.engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args)

    def query(self, sql, **params):
        from sqlalchemy import text
        with self.engine.connect() as conn:
            return [dict(r._mapping) for r in conn.execute(text(sql), params)]

    def query_one(self, sql, **params):
        rows = self.query(sql, **params)
        return rows[0] if rows else None

    def execute(self, sql, **params):
        from sqlalchemy import text
        check_write(sql, self.readonly)
        with self.engine.begin() as conn:
            return conn.execute(text(sql), params).rowcount

    def close(self):
        self.engine.dispose()


# ---------------- 命令行：AI 临时查库统一走这里 ----------------
# 不要自己写 pymysql / sqlalchemy 连库，也不要把连接串、口令写进命令：
#   python -m common.db --env local "SELECT rowguid, projectname FROM cg_xxx WHERE projectname LIKE 'AUTO_%'"
#   python -m common.db --env local --write "UPDATE cg_xxx SET status = 2 WHERE rowguid = 'xxx'"
# 口令从 .env / 环境变量读取，不会打印；写操作同样受写保护约束（只读环境、改表结构、无 WHERE 都会被拦截）。

def _main(argv=None):
    import argparse
    import os
    import sys
    ap = argparse.ArgumentParser(prog="python -m common.db", description="按 project.yaml 的配置查库（不打印连接串和口令）")
    ap.add_argument("sql", help="要执行的 SQL")
    ap.add_argument("--env", default=os.getenv("ZTB_ENV", "local"))
    ap.add_argument("--write", action="store_true", help="执行写操作（默认只允许查询）；只读环境会被拦截")
    ap.add_argument("--limit", type=int, default=50, help="最多显示的行数，默认 50")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    from common.config import EnvNotConfigured, get_env, load_project, require
    try:
        env = get_env(load_project(), a.env)
    except KeyError as e:
        print(str(e).strip('"'))
        return 2
    if not env.get("db"):
        print(f"环境 {a.env} 没有配置数据库（测试环境一般不连库）。")
        return 2
    try:
        database = DB(require(env, "db.url"), readonly=bool(env.get("readonly", False)))
    except EnvNotConfigured as e:
        print(f"数据库配置不全：{e}")
        return 2
    sql = a.sql.strip().rstrip(";")
    is_query = sql.split(None, 1)[0].lower() in ("select", "show", "desc", "describe", "explain", "with")
    try:
        if not is_query:
            if not a.write:
                print("这不是查询语句。确实要写，加 --write（只动 AUTO_ 数据，遵守数据安全规则）。")
                return 2
            n = database.execute(sql)
            print(f"影响 {n} 行")
            return 0
        rows = database.query(sql)
    except WriteBlocked as e:
        print(f"[被写保护拦截] {e}")
        return 3
    except Exception as e:  # noqa: BLE001
        print(f"执行失败：{type(e).__name__}: {str(e).splitlines()[0][:300]}")
        return 1
    finally:
        database.close()
    if not rows:
        print("（无结果）")
        return 0
    cols = list(rows[0].keys())
    print(" | ".join(cols))
    for r in rows[:a.limit]:
        print(" | ".join(("" if r[c] is None else str(r[c]))[:60] for c in cols))
    if len(rows) > a.limit:
        print(f"……共 {len(rows)} 行，只显示前 {a.limit} 行（--limit 调整）")
    return 0


if __name__ == "__main__":
    import sys as _sys
    _sys.exit(_main())

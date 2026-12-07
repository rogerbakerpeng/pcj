"""打包免安装运行环境：官方免安装版 Python + 框架依赖，解压到 ztb_autotest/runtime/ 即可用，不用每个人装 Python 和 pip。

由维护人在**一台能上网的电脑**上执行一次（推荐 Windows；Linux / macOS 也能打 Windows 包，只是打完没法当场试跑）：

    python tools/build_runtime.py                                   # 默认 Python 3.11.9，从官方地址下载
    python tools/build_runtime.py --mirror cn                       # 用国内镜像（python 用 npmmirror，依赖用清华源）
    python tools/build_runtime.py --python-zip D:/下载/python-3.11.9-embed-amd64.zip   # 已下好的免安装版，不再下载
    python tools/build_runtime.py --index-url http://<内网源>/simple --trusted-host <内网源主机>   # 公司内网 pip 源
    python tools/build_runtime.py --with-chromium                   # 顺带打包 Playwright 自带的浏览器（约 +150MB，一般不需要）

产物：dist/ztb_runtime_py<版本>_<日期>.zip（约 80～120 MB），里面是 runtime/ 目录。
发布：在框架仓库 GitHub 页面 → Releases → 新建，tag 填 runtime-py<版本>-<日期>（必须 runtime- 开头），附件传这个 zip。
     不要把 zip 提交进 Git（仓库会永久变大，超过 100 MB 还推不上去）。
大家使用：在 ztb_autotest 目录执行 ztb --get-runtime，自动下载最新的运行环境包并解压到 runtime/（只用系统自带的 PowerShell）；
     或者手工把 zip 解压到 ztb_autotest 目录下（得到 ztb_autotest/runtime/python/python.exe）。之后命令一律用 ztb：

    ztb tools/init_config.py          （Windows 命令行；Git Bash 里写 ./ztb）

- 浏览器不用打包：框架默认用电脑上已有的 Chrome / Edge
- 依赖（requirements.txt）没变就不用重打；变了，setup_env.py 会提示「运行环境包过期」
- 只打 64 位 Windows 包（公司电脑都是）；打包机本身要有 Python 3.9+ 和 pip（打完可以卸掉）
"""
import argparse
import datetime
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "runtime"
DIST = ROOT / "dist"
CACHE = ROOT / "build" / "cache"
REQ = ROOT / "requirements.txt"

PY_URLS = {
    "official": "https://www.python.org/ftp/python/{v}/python-{v}-embed-amd64.zip",
    "cn": "https://registry.npmmirror.com/-/binary/python/{v}/python-{v}-embed-amd64.zip",
}
PIP_INDEX = {"official": None, "cn": "https://pypi.tuna.tsinghua.edu.cn/simple"}
# 打完之后在 Windows 上用自带的 python 试导入这些包
SMOKE_IMPORTS = ["pytest", "playwright.sync_api", "yaml", "requests", "sqlalchemy", "pymysql", "lxml", "zeep", "flask"]


def _console_utf8():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


def requirements_hash():
    """requirements.txt 的指纹（去掉注释和空白），setup_env.py 用它判断运行环境包是不是过期了。"""
    lines = [ln.split("#", 1)[0].strip() for ln in REQ.read_text(encoding="utf-8").splitlines()]
    text = "\n".join(sorted(ln for ln in lines if ln))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def windows_requirements():
    """按 Windows 目标整理依赖：带 sys_platform == "win32" 条件的保留并去掉条件（打包机可能不是 Windows），其他平台专用的去掉。"""
    out = []
    for raw in REQ.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if ";" in line:
            spec, marker = (x.strip() for x in line.split(";", 1))
            if "sys_platform" in marker and "win32" not in marker:
                continue
            line = spec
        out.append(line)
    return out + ["pip"]          # 带上 pip，以后在运行环境里临时补装包也能用


def download(url, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 1_000_000:
        print(f"  已有缓存：{dest.name}")
        return dest
    print(f"  下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "ztb-build-runtime"})
    with urllib.request.urlopen(req, timeout=120) as r:
        data = r.read()
    if len(data) < 1_000_000:
        raise RuntimeError(f"下载内容太小（{len(data)} 字节），可能是错误页面：{url}")
    dest.write_bytes(data)
    return dest


def prepare_python(args, pydir):
    """解压免安装版 Python，并打开 site（默认关闭，不开就装不了第三方包）。"""
    if args.python_zip:
        src = Path(args.python_zip)
    else:
        url = args.python_url or PY_URLS[args.mirror].format(v=args.python_version)
        src = download(url, CACHE / f"python-{args.python_version}-embed-amd64.zip")
    with zipfile.ZipFile(src) as z:
        z.extractall(pydir)
    pth = next(pydir.glob("python*._pth"), None)
    if pth is None:
        raise RuntimeError(f"{src} 里没有 python*._pth，不像是官方免安装版（embed-amd64）")
    m = re.match(r"python(\d)(\d+)\._pth", pth.name)
    py_tag = f"{m.group(1)}.{m.group(2)}"
    lines = [ln for ln in pth.read_text(encoding="utf-8").splitlines() if ln.strip() not in ("#import site", "import site")]
    lines += ["Lib\\site-packages", "import site"]
    pth.write_text("\n".join(lines) + "\n", encoding="utf-8")
    site = pydir / "Lib" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    # 让 ztb_autotest 根目录和 tools/ 在导入路径上：免安装版按隔离模式运行，忽略 PYTHONPATH、也不自动加脚本所在目录，
    # python -m common.db、tools 里脚本互相导入都要靠它（site-packages 往上四级是 ztb_autotest）
    (site / "ztb_root.pth").write_text("../../../..\n../../../../tools\n", encoding="utf-8")
    return py_tag, site


def install_packages(args, py_tag, site):
    reqs = windows_requirements()
    cmd = [sys.executable, "-m", "pip", "install", "--target", str(site), "--platform", "win_amd64",
           "--python-version", py_tag, "--implementation", "cp", "--only-binary=:all:",
           "--no-compile", "--disable-pip-version-check", "--upgrade"]
    index = args.index_url or PIP_INDEX.get(args.mirror)
    if index:
        cmd += ["--index-url", index]
    if args.trusted_host:
        cmd += ["--trusted-host", args.trusted_host]
    cmd += reqs
    print(f"  安装依赖（目标：Windows 64 位 / Python {py_tag}）：{' '.join(reqs)}")
    r = subprocess.run(cmd)
    if r.returncode != 0:
        raise RuntimeError("依赖安装失败。常见原因：网络不通（试 --mirror cn 或 --index-url 内网源）；"
                           "某个包没有 Windows 版 wheel（看上面 pip 的报错是哪个包）")
    for junk in site.glob("**/__pycache__"):
        shutil.rmtree(junk, ignore_errors=True)


def smoke_test(pydir):
    exe = pydir / "python.exe"
    if os.name != "nt":
        print("  （打包机不是 Windows，跳过试跑；请在 Windows 上解压后执行 ztb tools/setup_env.py 确认）")
        return True
    code = "import " + ", ".join(SMOKE_IMPORTS) + "; import sys; print('ok', sys.version.split()[0])"
    r = subprocess.run([str(exe), "-c", code], capture_output=True, text=True)
    print(f"  试跑：{(r.stdout or r.stderr).strip()[:300]}")
    return r.returncode == 0


def bundle_chromium(pydir, rtdir):
    if os.name != "nt":
        print("  --with-chromium 只能在 Windows 打包机上用，已跳过")
        return
    env = {**os.environ, "PLAYWRIGHT_BROWSERS_PATH": str(rtdir / "ms-playwright")}
    subprocess.run([str(pydir / "python.exe"), "-m", "playwright", "install", "chromium"], env=env, check=True)


def main():
    _console_utf8()
    ap = argparse.ArgumentParser(description="打包免安装运行环境（Python + 框架依赖）")
    ap.add_argument("--python-version", default="3.11.9", help="免安装版 Python 版本（默认 3.11.9）")
    ap.add_argument("--mirror", choices=list(PY_URLS), default="official", help="official 官方地址 / cn 国内镜像")
    ap.add_argument("--python-url", help="免安装版 Python 的下载地址（内网镜像时用）")
    ap.add_argument("--python-zip", help="已下载好的 python-<版本>-embed-amd64.zip，不再下载")
    ap.add_argument("--index-url", help="pip 源地址（公司内网源）")
    ap.add_argument("--trusted-host", help="pip 源是 http 时填它的主机名")
    ap.add_argument("--with-chromium", action="store_true", help="顺带打包 Playwright 自带浏览器（一般不需要）")
    a = ap.parse_args()

    print(f"打包机：{platform.system()} {platform.machine()}，Python {platform.python_version()}")
    shutil.rmtree(BUILD, ignore_errors=True)
    rtdir = BUILD / "runtime"
    pydir = rtdir / "python"
    pydir.mkdir(parents=True)
    try:
        print("1/4 准备免安装版 Python")
        py_tag, site = prepare_python(a, pydir)
        print("2/4 安装框架依赖")
        install_packages(a, py_tag, site)
        if a.with_chromium:
            bundle_chromium(pydir, rtdir)
        print("3/4 试跑")
        smoke_ok = smoke_test(pydir)
    except Exception as e:  # noqa: BLE001
        print(f"\n✘ 打包失败：{e}")
        return 1
    if not smoke_ok:
        print("\n✘ 试跑没通过，见上面的报错；包没有生成")
        return 1

    info = {
        "python": a.python_version,
        "requirements_hash": requirements_hash(),
        "packages": sorted(p.name.split("-")[0] for p in site.glob("*.dist-info")),
        "built_at": datetime.datetime.now().isoformat(timespec="seconds"),
        "built_on": f"{platform.system()} {platform.release()}",
        "chromium": bool(a.with_chromium),
    }
    (rtdir / "VERSION.json").write_text(json.dumps(info, ensure_ascii=False, indent=1), encoding="utf-8")
    (rtdir / "说明.txt").write_text(
        "ztb_autotest 免安装运行环境。解压到 ztb_autotest 目录下（得到 ztb_autotest\\runtime\\python\\python.exe），\n"
        "之后命令一律用 ztb，例如：ztb tools/init_config.py（Git Bash 里写 ./ztb）。不要把这个目录提交进 Git。\n",
        encoding="utf-8")

    print("4/4 打包")
    DIST.mkdir(exist_ok=True)
    out = DIST / f"ztb_runtime_py{a.python_version}_{datetime.date.today():%Y%m%d}.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(rtdir.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(BUILD).as_posix())
    out.write_bytes(buf.getvalue())
    print(f"\n✔ 已生成 {out.relative_to(ROOT)}（{out.stat().st_size / 1e6:.0f} MB），依赖指纹 {info['requirements_hash']}")
    print("  发给大家：解压到 ztb_autotest 目录下，执行 ztb tools/setup_env.py 检查。不要提交进 Git（runtime/ 已在 .gitignore）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

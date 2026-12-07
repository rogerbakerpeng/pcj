"""框架公共代码（框架层）。

导入时做一件事：Windows 上把临时目录（TEMP / TMP）改到 ztb_autotest/.runtime/tmp。
一台公司电脑上，Playwright 的浏览器驱动在系统临时目录建文件夹被拒（EPERM: operation not permitted, mkdtemp
'C:\\Users\\...\\AppData\\Local\\Temp\\playwright-artifacts-...'），浏览器起不来；换到工程自己的目录就能写。
设置环境变量 ZTB_KEEP_TEMP=1 可以保留系统临时目录。
"""
import os as _os

if _os.name == "nt" and _os.environ.get("ZTB_KEEP_TEMP") != "1":
    _tmp = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), ".runtime", "tmp")
    try:
        _os.makedirs(_tmp, exist_ok=True)
        _os.environ["TEMP"] = _os.environ["TMP"] = _tmp
        import tempfile as _tempfile
        _tempfile.tempdir = None          # 让 tempfile 重新按新的 TEMP 取
    except OSError:
        pass

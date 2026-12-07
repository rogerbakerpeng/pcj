# 下载并安装免安装运行环境（只用 Windows 自带的 PowerShell，不需要 Python）
# 由 ztb.cmd 调用：  ztb --get-runtime                         从框架仓库的 GitHub Release 下载最新的运行环境包
#                    ztb --get-runtime D:\共享\ztb_runtime_x.zip  用已经拿到的包（共享盘、IM 传来的）
#                    ztb --get-runtime https://.../x.zip        指定下载地址（内网镜像）
# 仓库可用环境变量 ZTB_RUNTIME_REPO 改（默认 rogerbakerpeng/pcj）；公司网络要代理时，用系统代理设置
param([string]$Source = "")
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"            # 不显示进度条，下载快很多
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
try { [System.Net.WebRequest]::DefaultWebProxy.Credentials = [System.Net.CredentialCache]::DefaultNetworkCredentials } catch {}
$Root = Split-Path -Parent $PSScriptRoot           # tools 的上一级 = ztb_autotest
$Repo = if ($env:ZTB_RUNTIME_REPO) { $env:ZTB_RUNTIME_REPO } else { "rogerbakerpeng/pcj" }

function Say($msg) { Write-Host "[ztb] $msg" }

try {
    $zip = $null; $digest = $null
    if ($Source -and (Test-Path -LiteralPath $Source)) {
        $zip = (Resolve-Path -LiteralPath $Source).Path
        Say "使用本地运行环境包：$zip"
    } else {
        $url = $Source
        if (-not $url) {
            Say "查询 https://github.com/$Repo/releases 上最新的运行环境包……"
            $rels = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases?per_page=30" -Headers @{ "User-Agent" = "ztb" } -UseBasicParsing
            $rel = $rels | Where-Object { $_.tag_name -like "runtime-*" -and -not $_.draft } | Select-Object -First 1
            if (-not $rel) { throw "仓库 $Repo 的 Releases 里没有 runtime- 开头的运行环境包，请维护人按 tools/build_runtime.py 的说明打包并上传" }
            $asset = $rel.assets | Where-Object { $_.name -like "ztb_runtime_*.zip" } | Select-Object -First 1
            if (-not $asset) { throw "Release $($rel.tag_name) 里没有 ztb_runtime_*.zip 附件" }
            $url = $asset.browser_download_url
            if ($asset.digest) { $digest = ($asset.digest -replace "^sha256:", "").ToLower() }
            Say "最新版本：$($rel.tag_name)（$([math]::Round($asset.size / 1MB)) MB）"
        }
        $zip = Join-Path $env:TEMP ("ztb_runtime_" + [guid]::NewGuid().ToString("N") + ".zip")
        Say "下载 $url"
        Say "（约 80 MB，网速慢时要几分钟，请稍候）"
        Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing -Headers @{ "User-Agent" = "ztb" }
    }
    Unblock-File -LiteralPath $zip
    if ($digest) {
        $actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLower()
        if ($actual -ne $digest) { throw "下载的文件校验不对（可能没下完整），请重试" }
        Say "文件校验通过"
    }

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z = [System.IO.Compression.ZipFile]::OpenRead($zip)
    $ok = $z.Entries | Where-Object { $_.FullName -eq "runtime/python/python.exe" }
    $z.Dispose()
    if (-not $ok) { throw "这个包里没有 runtime/python/python.exe，不是 tools/build_runtime.py 打的运行环境包" }

    $rt = Join-Path $Root "runtime"
    if (Test-Path -LiteralPath $rt) {
        $old = Join-Path $Root ("runtime.old_" + (Get-Date -Format "yyyyMMddHHmmss"))
        Say "已有 runtime\，先改名为 $(Split-Path -Leaf $old)，新的装好后删除"
        Rename-Item -LiteralPath $rt -NewName (Split-Path -Leaf $old)
    }
    Say "解压到 $Root\runtime\ ……"
    [System.IO.Compression.ZipFile]::ExtractToDirectory($zip, $Root)
    Get-ChildItem -LiteralPath $rt -Recurse -File | Unblock-File
    if ($old -and (Test-Path -LiteralPath $old)) { Remove-Item -LiteralPath $old -Recurse -Force -ErrorAction SilentlyContinue }
    if (-not $Source -or -not (Test-Path -LiteralPath $Source)) { Remove-Item -LiteralPath $zip -Force -ErrorAction SilentlyContinue }

    Say "安装完成，做一次环境检查："
    Push-Location $Root
    & (Join-Path $rt "python\python.exe") "tools\setup_env.py" "--no-git"
    Pop-Location
    exit 0
} catch {
    Say "失败：$($_.Exception.Message)"
    Say "可以改用手工方式：浏览器打开 https://github.com/$Repo/releases 下载 ztb_runtime_*.zip，然后执行 ztb --get-runtime <下载的文件路径>"
    if ($old -and (Test-Path -LiteralPath $old) -and -not (Test-Path -LiteralPath (Join-Path $Root "runtime"))) {
        Rename-Item -LiteralPath $old -NewName "runtime"
        Say "已恢复原来的 runtime\"
    }
    exit 1
}

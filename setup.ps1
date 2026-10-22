# 指数投资分析技能 · Windows 一键安装（v78 新增，无需 git）
#
#   powershell -ExecutionPolicy Bypass -File setup.ps1
#
# 和 setup.sh 是同一件事的两条入口：本文件只负责把 remote_sync.py 取下来，
# 再由它「只走 HTTPS + 校验 sha」把整份程序安装到本机。
# 为什么不再依赖 git：中文 Windows / DSH / 多数沙箱默认没有 git，
# 旧安装链（git clone）在用户最常用的环境里根本跑不起来。
$ErrorActionPreference = "Stop"
$repo = "rising-of-the-dragon/index-investment-analysis"
$raw = "https://gitee.com/$repo/raw/main"
$dest = if ($env:INDEX_SKILL_DIR) { $env:INDEX_SKILL_DIR } else { Join-Path $HOME "index-investment-analysis" }

$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command python3 -ErrorAction SilentlyContinue }
if (-not $py) {
    Write-Host "✗ 没找到 Python。本技能需要 Python 3.9+，装好后再跑本脚本。" -ForegroundColor Red
    exit 1
}

$tmp = Join-Path $env:TEMP "iia_remote_sync.py"
Write-Host "↓ 取 remote_sync.py"
Invoke-WebRequest -UseBasicParsing -Uri "$raw/remote_sync.py" -OutFile $tmp

Write-Host "↓ 安装到 $dest"
& $py.Source $tmp install --dest $dest
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "✓ 就绪。下一步：" -ForegroundColor Green
Write-Host "    cd `"$dest`""
Write-Host "    python preflight.py"
Write-Host "    python analyze.py 沪深300 --synthetic   # 没有 token 时先验证链路"

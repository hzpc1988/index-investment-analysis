# index-investment-analysis - zero-Python Windows bootstrapper (v390)
#
# Run from Gitee raw (no git, no Python needed):
#   powershell -ExecutionPolicy Bypass -File setup.ps1
# or, when this file is already on disk:
#   powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Dest "D:\DSH\workspace\index-investment-analysis"
#
# What it does
#   1. Discovers a runnable Python >= 3.9 (explicit path, PATH, common user install dirs, private runtime).
#   2. Only when none exists: downloads the official python.org embeddable ZIP (3.13.1, amd64),
#      verifies its pinned SHA-256 and extracts it under the DSH-readable runtime directory.
#      It does NOT edit PATH, the registry, file associations, or any other installed Python.
#   3. Uses that Python to run the repository's single install implementation, install.py, with remote_sync.py beside it for HTTPS + blob SHA checks.
#   4. Optionally imports a Lixinger token from a private local file into the local private store.
#      The token is never accepted as a command-line value, never printed and never written to the repo.
#
# Exit codes: 0 installed/ready-to-configure, 1 setup failed, 2 bad arguments, 3 -DiscoverOnly found none.
[CmdletBinding()]
param(
    [string]$Dest = $env:INDEX_SKILL_DIR,
    [string]$PythonPath = $env:IIA_PYTHON,
    [string]$RuntimeDir = $env:IIA_PY_RUNTIME,
    [string]$LixingerTokenFile = "",
    [string]$PythonZipPath = "",
    [string]$RemoteSyncPath = "",
    [switch]$DiscoverOnly,
    [switch]$IgnoreSystemPython
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 -bor [Net.SecurityProtocolType]::Tls11 } catch { }
$repo = "rising-of-the-dragon/index-investment-analysis"
$raw = "https://gitee.com/$repo/raw/main"
$PyVersion = "3.13.1"
$PyUrl = "https://www.python.org/ftp/python/$PyVersion/python-$PyVersion-embed-amd64.zip"
$PySha256 = "7b7923ff0183a8b8fca90f6047184b419b108cb437f75fc1c002f9d2f8bcec16"

function Write-Step([string]$m) { Write-Host "==> $m" }
function Write-Err([string]$m) { Write-Host "ERROR: $m" -ForegroundColor Red }

if (-not $Dest) {
    $dshWorkspace = Join-Path $HOME "Documents\deepseek-harness\default-workspace"
    if (Test-Path -LiteralPath $dshWorkspace -PathType Container) { $Dest = Join-Path $dshWorkspace "index-investment-analysis" }
    else { $Dest = Join-Path $HOME "index-investment-analysis" }
}
$Dest = [IO.Path]::GetFullPath($Dest)
if (-not $RuntimeDir) {
    $RuntimeDir = Join-Path (Split-Path -Parent $Dest) ".iia_runtime\python313"
}
$RuntimeDir = [IO.Path]::GetFullPath($RuntimeDir)

function Test-Python([string]$exe) {
    if (-not $exe) { return $null }
    if (-not (Test-Path -LiteralPath $exe -PathType Leaf)) { return $null }
    if ($exe -match '\\WindowsApps\\') { return $null }  # Microsoft Store stub is not a real interpreter
    try {
        $out = & $exe -c "import sys; print(str(sys.version_info[0])+'.'+str(sys.version_info[1]))" 2>$null
        if ($LASTEXITCODE -ne 0) { return $null }
        $s = (($out | Select-Object -First 1) -as [string]).Trim()
        if ($s -notmatch '^(\d+)\.(\d+)$') { return $null }
        $maj = [int]$Matches[1]; $min = [int]$Matches[2]
        if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 9)) { return $s }
    } catch { }
    return $null
}

function Find-Python {
    $tried = @()
    if ($PythonPath) {
        $v = Test-Python $PythonPath
        if (-not $v) { throw "IIA_PYTHON / -PythonPath is not a runnable Python >= 3.9: $PythonPath" }
        return [pscustomobject]@{ Path = [IO.Path]::GetFullPath($PythonPath); Version = $v; Source = "explicit" }
    }
    $cands = @()
    $portable = Join-Path $RuntimeDir "python.exe"
    $cands += [pscustomobject]@{ Path = $portable; Source = "private-runtime" }
    if (-not $IgnoreSystemPython) {
        foreach ($name in @("python.exe", "python3.exe")) {
            try {
                Get-Command $name -All -CommandType Application -ErrorAction SilentlyContinue | ForEach-Object {
                    $cands += [pscustomobject]@{ Path = $_.Source; Source = "PATH" }
                }
            } catch { }
        }
        $patterns = @(
            (Join-Path $env:LOCALAPPDATA "Programs\Python\Python3*\python.exe"),
            (Join-Path $HOME "AppData\Local\Programs\Python\Python3*\python.exe"),
            (Join-Path $env:ProgramFiles "Python3*\python.exe")
        )
        if (${env:ProgramFiles(x86)}) { $patterns += (Join-Path ${env:ProgramFiles(x86)} "Python3*\python.exe") }
        foreach ($pat in $patterns) {
            try {
                Get-ChildItem -Path $pat -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object {
                    $cands += [pscustomobject]@{ Path = $_.FullName; Source = "common-install" }
                }
            } catch { }
        }
    }
    foreach ($c in $cands) {
        $p = $c.Path
        if (-not $p -or ($tried -contains $p)) { continue }
        $tried += $p
        $v = Test-Python $p
        if ($v) { return [pscustomobject]@{ Path = $p; Version = $v; Source = $c.Source } }
    }
    return $null
}

function Save-Download([string]$Uri, [string]$OutFile) {
    try { Remove-Item -LiteralPath $OutFile -Force -ErrorAction SilentlyContinue } catch { }
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $Uri -OutFile $OutFile -TimeoutSec 180 -Headers @{ "User-Agent" = "iia-bootstrap/390" }
        if ((Test-Path -LiteralPath $OutFile) -and ((Get-Item -LiteralPath $OutFile).Length -gt 0)) { return }
    } catch { Write-Host "  Invoke-WebRequest failed: $($_.Exception.Message)" }
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        try {
            & $curl.Source -fsSL --retry 3 --connect-timeout 25 -o $OutFile $Uri
            if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $OutFile) -and ((Get-Item -LiteralPath $OutFile).Length -gt 0)) { return }
        } catch { }
    }
    throw "Download failed: $Uri"
}

function Install-PortablePython {
    $arch = $env:PROCESSOR_ARCHITECTURE
    if ($arch -and $arch -match 'ARM') { throw "Automatic portable Python download currently supports Windows x64 only (found $arch). Install Python 3.9+ manually and rerun." }
    Write-Step "No usable Python found. Installing private embeddable Python $PyVersion into $RuntimeDir (no PATH/registry changes)"
    $parent = Split-Path -Parent $RuntimeDir
    if (-not (Test-Path -LiteralPath $parent)) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
    $zip = Join-Path $parent "python-$PyVersion-embed-amd64.zip"
    if ($PythonZipPath) {
        if (-not (Test-Path -LiteralPath $PythonZipPath -PathType Leaf)) { throw "PythonZipPath not found: $PythonZipPath" }
        $zip = $PythonZipPath
        Write-Step "Using pre-downloaded official package: $zip"
    } else {
        Write-Step "Downloading $PyUrl"
        Save-Download $PyUrl $zip
    }
    $actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actual -ne $PySha256) { throw "Python package SHA-256 mismatch. Expected $PySha256 but got $actual. Refusing to execute." }
    Write-Host "  SHA-256 verified: $actual"
    $stage = "$RuntimeDir.staging-$PID"
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    New-Item -ItemType Directory -Path $stage -Force | Out-Null
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [IO.Compression.ZipFile]::ExtractToDirectory($zip, $stage)
    if (-not (Test-Path -LiteralPath (Join-Path $stage "python.exe") -PathType Leaf)) { throw "Archive did not contain python.exe at its root." }
    # Embeddable Python ships with an isolated ._pth search path. Enable site and add ONLY this
    # project's install directory so repository-relative imports (atlas.py -> build_id.py, config.py)
    # work without touching global site-packages or any other Python installation.
    $pth = Get-ChildItem -LiteralPath $stage -Filter "python*._pth" | Select-Object -First 1
    if ($pth) {
        $lines = New-Object System.Collections.Generic.List[string]
        foreach ($ln in [IO.File]::ReadAllLines($pth.FullName)) {
            if ($ln -match '^\s*#\s*import\s+site\s*$') { $lines.Add("import site") } else { $lines.Add($ln) }
        }
        if (-not ($lines | Where-Object { $_ -eq $Dest })) { $lines.Add($Dest) }
        [IO.File]::WriteAllLines($pth.FullName, $lines, (New-Object System.Text.UTF8Encoding($false)))
    }
    if (Test-Path -LiteralPath $RuntimeDir) { Remove-Item -LiteralPath $RuntimeDir -Recurse -Force }
    Move-Item -LiteralPath $stage -Destination $RuntimeDir
    $exe = Join-Path $RuntimeDir "python.exe"
    $v = Test-Python $exe
    if (-not $v) { throw "Portable Python extracted but failed self-test: $exe" }
    Write-Host "  Portable Python OK: $exe (v$v). Only this private runtime directory was created."
    return [pscustomobject]@{ Path = $exe; Version = $v; Source = "portable-embeddable" }
}

try {
    $py = Find-Python
    if (-not $py) {
        if ($DiscoverOnly) { Write-Host "PYTHON_FOUND=false"; exit 3 }
        $py = Install-PortablePython
    }
    Write-Host "PYTHON_FOUND=true"
    Write-Host "PYTHON_PATH=$($py.Path)"
    Write-Host "PYTHON_VERSION=$($py.Version)"
    Write-Host "PYTHON_SOURCE=$($py.Source)"
    Write-Host "RUNTIME_DIR=$RuntimeDir"
    if ($DiscoverOnly) { exit 0 }

    Write-Step "Installing repository from Gitee (HTTPS + per-file blob SHA verification) to $Dest with install.py"
    if (-not (Test-Path -LiteralPath $Dest)) { New-Item -ItemType Directory -Path $Dest -Force | Out-Null }
    # Child-process only: make the embedded Python emit UTF-8 on every Windows code page.
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    $tmpDir = Join-Path ([IO.Path]::GetTempPath()) ("iia_install_" + [guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
    $tmpInstall = Join-Path $tmpDir "install.py"
    $tmpRemote = Join-Path $tmpDir "remote_sync.py"
    $oldPythonPath = $env:PYTHONPATH
    try {
        Save-Download "$raw/install.py" $tmpInstall
        if ($RemoteSyncPath) {
            if (-not (Test-Path -LiteralPath $RemoteSyncPath -PathType Leaf)) { throw "RemoteSyncPath not found: $RemoteSyncPath" }
            Copy-Item -LiteralPath $RemoteSyncPath -Destination $tmpRemote -Force
        } else {
            Save-Download "$raw/remote_sync.py" $tmpRemote
        }
        $env:PYTHONPATH = $tmpDir + $(if ($oldPythonPath) { ";" + $oldPythonPath } else { "" })
        & $py.Path $tmpInstall --dest $Dest
        $rc = $LASTEXITCODE
    } finally {
        $env:PYTHONPATH = $oldPythonPath
        Remove-Item -LiteralPath $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
    if ($rc -ne 0) { throw "install.py failed with exit code $rc" }

    $tokenImported = $false
    if ($LixingerTokenFile) {
        if (-not (Test-Path -LiteralPath $LixingerTokenFile -PathType Leaf)) { throw "LixingerTokenFile not found: $LixingerTokenFile" }
        Write-Step "Importing Lixinger token from private local file (value is never printed or stored in the repo)"
        $env:IIA_SETUP_REPO = $Dest
        $env:IIA_SETUP_TOKEN_FILE = $LixingerTokenFile
        & $py.Path -c "import os, pathlib, sys; sys.path.insert(0, os.environ['IIA_SETUP_REPO']); import token_restore; token_restore.install_from_private_file(pathlib.Path(os.environ['IIA_SETUP_TOKEN_FILE']))"
        $tokenImportRc = $LASTEXITCODE
        Remove-Item Env:IIA_SETUP_REPO, Env:IIA_SETUP_TOKEN_FILE -ErrorAction SilentlyContinue
        if ($tokenImportRc -ne 0) { throw "Lixinger token import failed; token file was not accepted." }
        $tokenImported = $true
    }

    Write-Host ""
    Write-Host "BOOTSTRAP_OK" -ForegroundColor Green
    Write-Host "  Python : $($py.Path) (v$($py.Version), $($py.Source))"
    Write-Host "  Repo   : $Dest"
    Write-Host "  Token  : $(if ($tokenImported) { 'imported from -LixingerTokenFile into local private store' } else { 'no import requested via -LixingerTokenFile; analysis will try private recovery once if token is missing' })"
    Write-Host "Next steps:"
    Write-Host "  cd `"$Dest`""
    if (-not $tokenImported) { Write-Host "  # Put your Lixinger token in ~/.lixinger_tokens, or set IIA_TOKEN_FILE / IIA_TOKEN_URL for one automatic recovery attempt" }
    Write-Host "  `"$($py.Path)`" install.py            # manual update (single update entry)"
    Write-Host "  `"$($py.Path)`" atlas.py <trigger>    # e.g. xuanzhi (the Chinese trigger word works in a UTF-8 terminal)"
    exit 0
} catch {
    Write-Err $_.Exception.Message
    exit 1
}

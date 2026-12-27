# install.ps1 -- one-shot guest-side installer for origin-vm-mcp.
# Run INSIDE the Windows VM/guest as Administrator:
#   powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1
#
# What it does:
#   1. locates the newest installed Origin (Origin 2021+ required)
#   2. installs Python 3.12 (ARM64 or AMD64, silent) if no Python >=3.9 exists
#   3. pip-installs pywin32 into that Python
#   4. writes the API token (env ORIGIN_API_TOKEN, or auto-generated and echoed)
#   5. opens the API port in Windows Firewall (Parallels subnet only)
#   6. registers a logon scheduled task "OriginAPI" that serves the MCP bridge
#
# Idempotent: safe to re-run.

$ErrorActionPreference = "Stop"
$WorkDir   = if ($env:ORIGIN_WORK_DIR)   { $env:ORIGIN_WORK_DIR }   else { "C:\OriginProbe" }
$Port      = if ($env:ORIGIN_API_PORT)   { $env:ORIGIN_API_PORT }   else { "8765" }
$Subnet    = if ($env:ORIGIN_SUBNET)     { $env:ORIGIN_SUBNET }     else { "10.211.55.0/24" }
$OriginRoot = if ($env:ORIGIN_INSTALL_ROOT) { $env:ORIGIN_INSTALL_ROOT } else { "C:\Program Files\OriginLab" }
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

function Fail($msg) { Write-Host "[FAIL] $msg" -ForegroundColor Red; exit 1 }
function Ok($msg)   { Write-Host "[ OK ] $msg" -ForegroundColor Green }

# --- 1. locate Origin -------------------------------------------------------
$originExe = $env:ORIGIN_EXE
if (-not $originExe) {
    $cands = Get-ChildItem -Path $OriginRoot -Directory -ErrorAction SilentlyContinue |
             Where-Object { $_.Name -match "Origin\d{4}$" } |
             Sort-Object { [int]($_.Name -replace "Origin","") } -Descending
    foreach ($c in $cands) {
        foreach ($n in @("Origin64.exe","Origin95_64.exe")) {
            $p = Join-Path $c.FullName $n
            if (Test-Path $p) { $originExe = $p; break }
        }
        if ($originExe) { break }
    }
}
if (-not $originExe) {
    Fail "No Origin installation found under '$OriginRoot'. Install Origin 2021+ first."
}
$ver = (Get-Item $originExe).VersionInfo.ProductVersion
Ok "Origin found: $originExe (v$ver)"

# --- 2. Python --------------------------------------------------------------
$py = $null
foreach ($c in @("C:\Tools\Python312\python.exe",
                 (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
                 "python.exe")) {
    try { $v = & $c -c "import sys;print(1 if sys.version_info>=(3,9) else 0)" 2>$null
          if ($v -eq "1") { $py = $c; break } } catch {}
}
if (-not $py) {
    $arch = if ($env:PROCESSOR_ARCHITECTURE -match "ARM64") { "arm64" } else { "amd64" }
    $installer = Join-Path $env:TEMP "python-3.12.10-$arch.exe"
    $url = "https://www.python.org/ftp/python/3.12.10/python-3.12.10-$arch.exe"
    Write-Host "downloading $url"
    Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
    & $installer /quiet InstallAllUsers=1 TargetDir=C:\Tools\Python312 PrependPath=1 Include_test=0 Include_launcher=0 | Out-Null
    $py = "C:\Tools\Python312\python.exe"
    if (-not (Test-Path $py)) { Fail "Python installation failed" }
}
Ok "Python: $py"

# --- 3. pywin32 -------------------------------------------------------------
& $py -m pip install --quiet --disable-pip-version-check pywin32 pillow 2>$null
& $py -c "import win32com.client" 2>$null
if ($LASTEXITCODE -ne 0) { Fail "pywin32 install failed" }
Ok "pywin32 ready"

# --- 4. deploy engine + token ----------------------------------------------
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null
Copy-Item (Join-Path $ScriptDir "origin_api.py") (Join-Path $WorkDir "origin_api.py") -Force
$tokenFile = Join-Path $WorkDir "api_token"
if ($env:ORIGIN_API_TOKEN) {
    Set-Content -Path $tokenFile -Value $env:ORIGIN_API_TOKEN -NoNewline
} elseif (-not (Test-Path $tokenFile)) {
    $bytes = New-Object byte[] 16
    (New-Object System.Security.Cryptography.RNGCryptoServiceProvider).GetBytes($bytes)
    $token = ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""
    Set-Content -Path $tokenFile -Value $token -NoNewline
    Write-Host "  token (also required on the host): $token" -ForegroundColor Yellow
}
Ok "engine deployed to $WorkDir"

# --- 5. firewall ------------------------------------------------------------
netsh advfirewall firewall delete rule name="origin-vm-mcp" 2>$null | Out-Null
netsh advfirewall firewall add rule name="origin-vm-mcp" dir=in action=allow `
    protocol=TCP localport=$Port remoteip=$Subnet | Out-Null
Ok "firewall rule: TCP $Port from $Subnet"

# --- 6. logon scheduled task ------------------------------------------------
$scheme = "C:\Tools\Python312\pythonw.exe"
if (-not (Test-Path $scheme)) { $scheme = $py.Replace("python.exe","pythonw.exe") }
schtasks /create /f /tn OriginAPI /tr "`"$scheme`" `"$WorkDir\origin_api.py`"" `
         /sc onlogon /it /ru $env:USERNAME | Out-Null
schtasks /run /tn OriginAPI | Out-Null
Start-Sleep -Seconds 3
Ok "scheduled task OriginAPI registered and started"
Write-Host ""
Write-Host "Guest setup complete. On the macOS host set:" -ForegroundColor Cyan
Write-Host "  ORIGIN_VM_URL=http://<guest-ip>:$Port"
Write-Host "  ORIGIN_API_TOKEN=$(Get-Content $tokenFile)"

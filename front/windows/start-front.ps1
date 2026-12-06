<#
.SYNOPSIS  Start the iReTune NTSP front (ntsp_shell.py) hidden in the background on Windows.
.DESCRIPTION
  Reads settings from ..\.env (copy ..\.env.example first and set BACKEND). Logs to ..\ntsp_front.log.
  The front holds the receiver's NTSP session, so STOPPING IT DROPS THAT SESSION. For that reason this script refuses
  to replace a running front unless you pass -Restart. Logic changes (ntsp_logic.py) never need a restart:
  edit the file and it is hot-reloaded, or call http://127.0.0.1:8099/reload.
.PARAMETER Python   Path to python.exe (default: py launcher / python on PATH). pythonw.exe next to it is used.
.PARAMETER Restart  Stop a running front first (only do this when the receiver is in standby or on another input).
#>
[CmdletBinding()]
param([string]$Python = '', [switch]$Restart)
$ErrorActionPreference = 'Stop'
$front = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$script = Join-Path $front 'ntsp_shell.py'
foreach ($f in 'ntsp_shell.py', 'ntsp_logic.py', 'silence.mp3') { if (-not (Test-Path (Join-Path $front $f))) { throw "missing $f in $front" } }
$envFile = Join-Path $front '.env'
if (-not (Test-Path $envFile)) { throw "no $envFile - copy .env.example to .env and set BACKEND=http://<bridge-host>:8097" }
if (-not (Select-String -Path $envFile -Pattern '^\s*BACKEND\s*=\s*http' -Quiet)) { throw "BACKEND is not set in $envFile" }

# find python
if (-not $Python) {
  $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
  if ($cmd -and $cmd.Source -notmatch 'WindowsApps') { $Python = $cmd.Source }
  elseif (Get-Command py.exe -ErrorAction SilentlyContinue) { $Python = (& py.exe -3 -c 'import sys;print(sys.executable)').Trim() }
}
if (-not $Python -or -not (Test-Path $Python)) { throw 'Python 3 not found. Install it from python.org (tick "Add to PATH") or pass -Python C:\path\python.exe' }
$pyw = Join-Path (Split-Path $Python) 'pythonw.exe'; if (-not (Test-Path $pyw)) { $pyw = $Python }
& $Python -m py_compile (Join-Path $front 'ntsp_shell.py') (Join-Path $front 'ntsp_logic.py')
if ($LASTEXITCODE -ne 0) { throw 'compile failed - not starting' }

$running = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'ntsp_shell\.py' })
if ($running.Count -gt 0) {
  if (-not $Restart) { Write-Host "front already running (pid $($running.ProcessId -join ',')). Restarting drops the receiver's session; use -Restart if the receiver is in standby/another input."; exit 1 }
  $running | ForEach-Object { Write-Host "stopping pid $($_.ProcessId)"; Stop-Process -Id $_.ProcessId -Force }
  Start-Sleep -Milliseconds 800
}
$p = Start-Process -FilePath $pyw -ArgumentList @('-u', "`"$script`"") -WorkingDirectory $front -WindowStyle Hidden -PassThru
$ok = $false
for ($i = 0; $i -lt 12 -and -not $ok; $i++) {
  Start-Sleep -Milliseconds 500
  $ok = (@(Get-NetTCPConnection -LocalPort 60096, 60097 -State Listen -ErrorAction SilentlyContinue).Count -ge 2)
}
if (-not $ok) { Write-Host "front did not start listening on 60096/60097 - see $front\ntsp_front.log"; exit 2 }
try { $s = Invoke-RestMethod http://127.0.0.1:8099/status -TimeoutSec 3; $v = "$($s.shell.version) / $($s.shell.logic)" } catch { $v = 'status n/a' }
Write-Host "front up (pid $($p.Id)), listening on tcp 60096/60097; $v"
Write-Host "status: http://127.0.0.1:8099/status   log: $front\ntsp_front.log"

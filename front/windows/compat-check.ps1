<#
.SYNOPSIS  Summarize the iReTune front log for a compatibility report (IPs and MACs stripped).
.DESCRIPTION
  Run this after you've used iReTune with your receiver for a bit (play a song, and if you can,
  a standby + power-on on iRadio). Then paste the printed summary into a GitHub compatibility report:
  https://github.com/derkenblosh/iReTune/issues/new?template=compatibility-report.yml
#>
[CmdletBinding()]
param([string]$Python = '', [string]$Log = '')
$ErrorActionPreference = 'Stop'
$front = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
$script = Join-Path $front 'compat_check.py'
if (-not (Test-Path $script)) { throw "missing $script" }
if (-not $Log) { $Log = Join-Path $front 'ntsp_front.log' }
if (-not $Python) {
  $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
  if ($cmd -and $cmd.Source -notmatch 'WindowsApps') { $Python = $cmd.Source }
  elseif (Get-Command py.exe -ErrorAction SilentlyContinue) { $Python = (& py.exe -3 -c 'import sys;print(sys.executable)').Trim() }
}
if (-not $Python -or -not (Test-Path $Python)) { throw 'Python 3 not found. Pass -Python C:\path\python.exe' }
if (-not (Test-Path $Log)) { throw "no front log at $Log — start the front, use your receiver, then run this again" }
& $Python $script $Log
exit $LASTEXITCODE

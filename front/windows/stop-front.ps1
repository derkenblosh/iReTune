<# Stop the iReTune NTSP front. This drops the receiver's NTSP session (put the receiver in standby or on another input first). #>
$running = @(Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'ntsp_shell\.py' })
if ($running.Count -eq 0) { Write-Host 'front is not running'; exit 0 }
$running | ForEach-Object { Write-Host "stopping pid $($_.ProcessId)"; Stop-Process -Id $_.ProcessId -Force }

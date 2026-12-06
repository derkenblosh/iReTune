<# Run once in an ELEVATED PowerShell: allow the receiver to reach the front (TCP 60096/60097, UDP 60096) on Private networks. #>
#Requires -RunAsAdministrator
New-NetFirewallRule -DisplayName 'iReTune NTSP front (TCP)' -Direction Inbound -Protocol TCP -LocalPort 60096, 60097 -Action Allow -Profile Private | Out-Null
New-NetFirewallRule -DisplayName 'iReTune NTSP front (UDP discovery)' -Direction Inbound -Protocol UDP -LocalPort 60096 -Action Allow -Profile Private | Out-Null
Write-Host 'Added inbound rules for TCP 60096-60097 and UDP 60096 (Private profile). Make sure your Wi-Fi/Ethernet network is set to Private.'

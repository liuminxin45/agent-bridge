#Requires -RunAsAdministrator
$name = "AGY Bridge Tailscale"
Get-NetFirewallRule -DisplayName $name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
New-NetFirewallRule -DisplayName $name -Direction Inbound -Protocol TCP -LocalPort 8765 `
  -Action Allow -RemoteAddress 100.64.0.0/10 -Profile Private,Domain
Get-NetFirewallRule -DisplayName $name | Format-List DisplayName,Enabled,Direction,Action,Profile

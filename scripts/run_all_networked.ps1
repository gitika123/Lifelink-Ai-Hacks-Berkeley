# Start ALL LifeLink networked agents for the live ASI:One demo.
#
# One command:  .\scripts\run_all_networked.ps1
#
# It opens one PowerShell window per agent (each connects to its Agentverse
# mailbox). Reseed FIRST with:  python scripts/run_networked_agents.py --purge
#
# Required agents for the engineered scenario (8u A- <72h -> center-1):
#   hospital, discovery, center-1, donor-1
# The others are optional (other branches); pass -All to launch all 8.

param([switch]$All)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

$required = @("hospital", "discovery", "center-1", "donor-1")
$optional = @("center-2", "center-3", "donor-2", "donor-3")
$agents = if ($All) { $required + $optional } else { $required }

Write-Host "Launching $($agents.Count) agents from $root ..." -ForegroundColor Cyan
Write-Host "Reminder: run 'python scripts/run_networked_agents.py --purge' once before this." -ForegroundColor Yellow

foreach ($a in $agents) {
    Start-Process powershell -ArgumentList @(
        "-NoExit",
        "-Command",
        "cd '$root'; python scripts/run_networked_agents.py --start $a"
    )
    Start-Sleep -Milliseconds 800
}

Write-Host "All agents launching in separate windows." -ForegroundColor Green
Write-Host "Wait for each to print 'Successfully registered as mailbox agent', then chat the hospital from ASI:One." -ForegroundColor Green

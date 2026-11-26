<#
.SYNOPSIS
    Runs a command inside the logged-in interactive Windows desktop session (Session 1+)
    from a headless SSH session (Session 0), waiting for completion and returning its logs.

.EXAMPLE
    .\scripts\run_interactive_session.ps1 `
      -UserId "ixdex99" `
      -Command "python" `
      -Arguments "D:\develop\snaporca\orca-test-bridge\python\tests\test_live_bugs.py --exe D:\develop\snaporca\orca-test-bridge\.work\pack-bd7057ce76-Release\snapmaker-orca.exe --out D:\develop\snaporca\incoming\live_suite" `
      -LogFile "D:\develop\snaporca\incoming\live_suite\runner.log"
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$UserId,

    [Parameter(Mandatory = $true)]
    [string]$Command,

    [string]$Arguments = "",

    [Parameter(Mandatory = $true)]
    [string]$LogFile,

    [string]$TaskName = "OrcaTestBridgeInteractive",

    [int]$TimeoutSeconds = 600
)

$ErrorActionPreference = "Stop"

$logDir = Split-Path -Parent $LogFile
if ($logDir -and -not (Test-Path $logDir)) {
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
}
if (Test-Path $LogFile) {
    Remove-Item -Force $LogFile
}

$wrapperPath = Join-Path $logDir "_interactive_wrapper.cmd"
$doneMarker  = Join-Path $logDir "_interactive_done.txt"
if (Test-Path $doneMarker) {
    Remove-Item -Force $doneMarker
}

$wrapperContent = @"
@echo off
chcp 65001 >nul
$Command $Arguments > "$LogFile" 2>&1
echo %ERRORLEVEL% > "$doneMarker"
"@
[System.IO.File]::WriteAllText($wrapperPath, $wrapperContent, [System.Text.UTF8Encoding]::new($false))

$action    = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$wrapperPath`""
$principal = New-ScheduledTaskPrincipal -UserId $UserId -LogonType Interactive -RunLevel Limited
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds ($TimeoutSeconds + 60))

Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null
Start-ScheduledTask -TaskName $TaskName

$deadline = (Get-Date).AddSeconds($TimeoutSeconds)
while (-not (Test-Path $doneMarker)) {
    if ((Get-Date) -gt $deadline) {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
        throw "Interactive task '$TaskName' timed out after ${TimeoutSeconds}s. Check $LogFile"
    }
    Start-Sleep -Seconds 2
}

$exitCode = (Get-Content -Path $doneMarker -Raw).Trim()
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

if (Test-Path $LogFile) {
    Get-Content -Path $LogFile
}
Write-Host "INTERACTIVE_EXIT_CODE=$exitCode"
exit ([int]$exitCode)

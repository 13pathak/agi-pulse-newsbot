# Runs the X reader (x_signals.py) on this PC twice a day, before What's hot (X_READER.md).
#
#   powershell -ExecutionPolicy Bypass -File x_reader_task.ps1            register (or update) the task
#   powershell -ExecutionPolicy Bypass -File x_reader_task.ps1 -Remove    remove it
#
# Times are this PC's clock. Each run starts up to 20 minutes after its time, at random,
# so X never sees a read at the same minute. A run missed while the PC was off or asleep
# runs as soon as it is back. Runs only while you are logged in to Windows: the reader
# needs a desktop for its (off-screen) browser window.
param(
    [string[]]$At = @("12:30", "17:15"),
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$name = "AGI Pulse X reader"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    Write-Output "Removed the '$name' task."
    return
}

$python = (Get-Command python -ErrorAction Stop).Source
if ($python -like "*WindowsApps*") { throw "python points to the Microsoft Store stub; install Python from python.org first." }
$pythonw = Join-Path (Split-Path $python) "pythonw.exe"   # no console window
$exe = if (Test-Path $pythonw) { $pythonw } else { $python }
$script = Join-Path $PSScriptRoot "x_signals.py"

$action = New-ScheduledTaskAction -Execute $exe -Argument "`"$script`"" -WorkingDirectory $PSScriptRoot
$triggers = foreach ($time in $At) { New-ScheduledTaskTrigger -Daily -At $time -RandomDelay (New-TimeSpan -Minutes 20) }
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 10) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $settings -Principal $principal `
    -Description "Reads your X timeline and trends for What's hot (agi-pulse-newsbot, X_READER.md). Read-only." -Force | Out-Null
Write-Output "Registered '$name': daily at $($At -join ' and ') (plus up to 20 min), using $exe"

# Has this PC download the videos GitHub asks for, every 10 minutes (PC_DOWNLOADS.md).
#
#   powershell -ExecutionPolicy Bypass -File pc_downloads_task.ps1            install (or update)
#   powershell -ExecutionPolicy Bypass -File pc_downloads_task.ps1 -Remove    remove it
#
# yt-dlp gets its own Python environment outside OneDrive, so it never touches your other
# Python packages. The task runs only while you are logged in to Windows: it uses your GitHub
# CLI login. It never wakes the PC.
param(
    [int]$EveryMinutes = 10,
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
$name = "AGI Pulse PC downloads"
$folder = Join-Path $env:LOCALAPPDATA "agi-pulse-newsbot"
$venv = Join-Path $folder "pc-downloads-venv"

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    if (Test-Path $venv) { Remove-Item -Recurse -Force $venv }
    Write-Output "Removed the '$name' task and its Python environment."
    return
}

foreach ($tool in "git", "gh", "node", "ffmpeg") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) { throw "$tool is not installed (or not on the PATH)." }
}
gh auth token | Out-Null
if ($LASTEXITCODE -ne 0) { throw "The GitHub CLI is not logged in: run 'gh auth login' first." }
$python = (Get-Command python -ErrorAction Stop).Source
if ($python -like "*WindowsApps*") { throw "python points to the Microsoft Store stub; install Python from python.org first." }

$pythonw = Join-Path $venv "Scripts\pythonw.exe"   # no console window
if (-not (Test-Path $pythonw)) {
    New-Item -ItemType Directory -Force $folder | Out-Null
    & $python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create the Python environment." }
}
& (Join-Path $venv "Scripts\python.exe") -m pip install -q -U --disable-pip-version-check -r (Join-Path $PSScriptRoot "requirements-pc.txt")
if ($LASTEXITCODE -ne 0) { throw "Could not install yt-dlp." }

$script = Join-Path $PSScriptRoot "pc_downloads.py"
$action = New-ScheduledTaskAction -Execute $pythonw -Argument "`"$script`" --work" -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -RunOnlyIfNetworkAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 60) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description "Downloads the YouTube videos agi-pulse-newsbot asks for and hands them to GitHub (PC_DOWNLOADS.md)." -Force | Out-Null
Write-Output "Registered '$name': every $EveryMinutes minutes, using $pythonw"

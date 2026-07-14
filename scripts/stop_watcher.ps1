# stop_watcher.ps1 — إيقاف Gmail watcher بأمان
# لا يوقف إلا العملية التي يثبت أنها watch_gmail.py هذا المشروع — لا Python أخرى.
# قفل العملية OS-level يتحرر تلقائيًا عند إيقاف العملية.

$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PidFile = Join-Path $ProjectRoot '.runtime\watcher.pid'

if (-not (Test-Path $PidFile)) {
    Write-Output "لا يوجد ملف PID — الـ watcher غير مشغّل عبر start_watcher (أو أوقف سابقًا)."
    exit 0
}

$savedPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
if (-not ($savedPid -match '^\d+$')) {
    Remove-Item $PidFile -Force -Confirm:$false
    Write-Output "ملف PID غير صالح — حُذف بأمان دون إيقاف أي عملية."
    exit 0
}

$proc = Get-CimInstance Win32_Process -Filter "ProcessId=$savedPid" -ErrorAction SilentlyContinue
if ($null -eq $proc) {
    Remove-Item $PidFile -Force -Confirm:$false
    Write-Output "PID $savedPid غير موجود (ملف قديم) — نُظِّف بأمان دون إيقاف أي عملية."
    exit 0
}

$cmd = [string]$proc.CommandLine
if (-not ($cmd -like '*watch_gmail.py*')) {
    Remove-Item $PidFile -Force -Confirm:$false
    Write-Output "PID $savedPid لا يعود لـ watcher هذا المشروع — لن تُوقف العملية، وحُذف ملف PID فقط."
    exit 0
}

Stop-Process -Id $savedPid -Force -Confirm:$false
Remove-Item $PidFile -Force -Confirm:$false -ErrorAction SilentlyContinue
Write-Output "Watcher stopped (PID $savedPid) — القفل الداخلي تحرر تلقائيًا بإنهاء العملية."
exit 0

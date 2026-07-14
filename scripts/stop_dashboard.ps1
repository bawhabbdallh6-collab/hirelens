# stop_dashboard.ps1 — إيقاف داشبورد HireLens بأمان
# لا يوقف إلا العملية التي يثبت أنها streamlit هذا المشروع تحديدًا — لا Python أخرى.

$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
$PidFile  = Join-Path $ProjectRoot '.runtime\dashboard.pid'
$PortFile = Join-Path $ProjectRoot '.runtime\dashboard.port'

if (-not (Test-Path $PidFile)) {
    Write-Output "لا يوجد ملف PID — الداشبورد غير مشغّل (أو أوقف سابقًا). لا شيء لفعله."
    exit 0
}

$savedPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
if (-not ($savedPid -match '^\d+$')) {
    Remove-Item $PidFile -Force -Confirm:$false
    Write-Output "ملف PID غير صالح — حُذف بأمان دون إيقاف أي عملية."
    exit 0
}

# التحقق أن الـ PID يعود فعلًا لعملية streamlit الخاصة بهذا المشروع قبل أي إيقاف
$proc = Get-CimInstance Win32_Process -Filter "ProcessId=$savedPid" -ErrorAction SilentlyContinue
if ($null -eq $proc) {
    Remove-Item $PidFile, $PortFile -Force -Confirm:$false -ErrorAction SilentlyContinue
    Write-Output "PID $savedPid غير موجود (ملف قديم) — نُظِّف بأمان دون إيقاف أي عملية."
    exit 0
}

$cmd = [string]$proc.CommandLine
$isOurs = ($cmd -like '*streamlit*') -and ($cmd -like '*dashboard*app.py*')
if (-not $isOurs) {
    Remove-Item $PidFile -Force -Confirm:$false
    Write-Output "PID $savedPid لا يعود لداشبورد هذا المشروع — لن تُوقف العملية، وحُذف ملف PID فقط."
    exit 0
}

Stop-Process -Id $savedPid -Force -Confirm:$false
Remove-Item $PidFile, $PortFile -Force -Confirm:$false -ErrorAction SilentlyContinue
Write-Output "Dashboard stopped (PID $savedPid) وملفات PID/port نُظِّفت."
exit 0

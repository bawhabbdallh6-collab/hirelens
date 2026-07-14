# start_watcher.ps1 — تشغيل Gmail watcher كعملية منفصلة بأمان (نسخة واحدة)
# الاستخدام:  powershell -ExecutionPolicy Bypass -File scripts\start_watcher.ps1 [-Production]
#
# طبقتا حماية من الازدواج: (1) هذا السكربت عبر .runtime\watcher.pid
# (2) قفل العملية OS-level داخل watch_gmail.py نفسه (gmail_watcher.lock) يبقى كما هو.
# لا يُشغَّل تلقائيًا من الداشبورد أو الاختبارات — تشغيل يدوي مقصود فقط.
# لا يطبع Gmail query ولا OAuth tokens ولا أي قيمة من .env.

param(
    [switch]$Production
)

$ErrorActionPreference = 'Stop'

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$Python  = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
$RuntimeDir = Join-Path $ProjectRoot '.runtime'
$LogsDir    = Join-Path $RuntimeDir 'logs'
$PidFile    = Join-Path $RuntimeDir 'watcher.pid'
$OutLog     = Join-Path $LogsDir 'watcher.out.log'
$ErrLog     = Join-Path $LogsDir 'watcher.err.log'

if (-not (Test-Path $Python)) {
    Write-Error "venv غير موجودة: أنشئها أولًا (python -m venv venv ثم pip install -r requirements.lock)"
    exit 1
}
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

# --- منع نسخة ثانية عبر PID file (قبل حتى قفل العملية الداخلي) ---
if (Test-Path $PidFile) {
    $savedPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($savedPid -match '^\d+$') {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$savedPid" -ErrorAction SilentlyContinue
        if ($null -ne $proc -and ([string]$proc.CommandLine) -like '*watch_gmail.py*') {
            Write-Output "Watcher already running (PID $savedPid) — لن تُشغَّل نسخة ثانية."
            exit 0
        }
    }
    Remove-Item $PidFile -Force -Confirm:$false
    Write-Output "تم تنظيف ملف PID قديم للـ watcher."
}

# --- preflight أولًا ---
$envIsProduction = $false
$envFile = Join-Path $ProjectRoot '.env'
if (Test-Path $envFile) {
    if (Select-String -Path $envFile -Pattern '^\s*APP_ENV\s*=\s*production\s*$' -Quiet) {
        $envIsProduction = $true
    }
}
$preflightArgs = @((Join-Path $ProjectRoot 'scripts\client_preflight.py'))
if ($Production -or $envIsProduction) { $preflightArgs += '--production' }

Write-Output "تشغيل client_preflight..."
& $Python @preflightArgs | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Error "client_preflight FAIL — لن يبدأ الـ watcher."
    exit 1
}
Write-Output "preflight PASS."

# --- التشغيل (قفل العملية الداخلي في watch_gmail.py يعمل كطبقة ثانية) ---
$proc = Start-Process -FilePath $Python `
    -ArgumentList @((Join-Path $ProjectRoot 'scripts\watch_gmail.py')) `
    -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog

Set-Content -Path $PidFile -Value $proc.Id -Encoding ascii

Start-Sleep -Seconds 3
if ($proc.HasExited) {
    Remove-Item $PidFile -Force -Confirm:$false -ErrorAction SilentlyContinue
    Write-Error "فشل بدء الـ watcher — راجع السجل: .runtime\logs\watcher.err.log"
    exit 1
}

Write-Output "Watcher started (PID $($proc.Id))."
Write-Output "السجلات: .runtime\logs\watcher.out.log / watcher.err.log"
exit 0

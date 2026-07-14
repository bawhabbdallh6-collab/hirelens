# start_dashboard.ps1 — تشغيل داشبورد HireLens بأمان (نسخة واحدة، localhost فقط)
# الاستخدام:  powershell -ExecutionPolicy Bypass -File scripts\start_dashboard.ps1 [-Port 8501] [-Production]
# لا يطبع أي قيمة من .env. السجلات في .runtime\logs\ وملف الـ PID في .runtime\dashboard.pid

param(
    [int]$Port = 8501,
    [switch]$Production
)

$ErrorActionPreference = 'Stop'

# جذر المشروع من موقع السكربت نفسه — يعمل من أي current directory
$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $ProjectRoot

$Python  = Join-Path $ProjectRoot 'venv\Scripts\python.exe'
$RuntimeDir = Join-Path $ProjectRoot '.runtime'
$LogsDir    = Join-Path $RuntimeDir 'logs'
$PidFile    = Join-Path $RuntimeDir 'dashboard.pid'
$PortFile   = Join-Path $RuntimeDir 'dashboard.port'
$OutLog     = Join-Path $LogsDir 'dashboard.out.log'
$ErrLog     = Join-Path $LogsDir 'dashboard.err.log'

if (-not (Test-Path $Python)) {
    Write-Error "venv غير موجودة: أنشئها أولًا (python -m venv venv ثم pip install -r requirements.lock)"
    exit 1
}
New-Item -ItemType Directory -Force -Path $LogsDir | Out-Null

# --- منع نسخة ثانية: PID موجود + عملية حية + سطر أوامرها يخص streamlit هذا المشروع ---
function Get-TrackedDashboardProcess {
    if (-not (Test-Path $PidFile)) { return $null }
    $savedPid = (Get-Content $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if (-not ($savedPid -match '^\d+$')) { return $null }
    $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$savedPid" -ErrorAction SilentlyContinue
    if ($null -eq $proc) { return $null }
    $cmd = [string]$proc.CommandLine
    if ($cmd -like '*streamlit*' -and $cmd -like "*dashboard*app.py*") { return $proc }
    return $null
}

$existing = Get-TrackedDashboardProcess
if ($null -ne $existing) {
    Write-Output "Dashboard already running (PID $($existing.ProcessId)) — لن تُشغَّل نسخة ثانية."
    exit 0
}
# ملف PID قديم لعملية ميتة/غير مطابقة → تنظيف آمن
if (Test-Path $PidFile) {
    Remove-Item $PidFile -Force -Confirm:$false
    Write-Output "تم تنظيف ملف PID قديم."
}

# --- preflight أولًا (بلا عرض أسرار) — وضع production تلقائيًا أو بـ -Production ---
$envIsProduction = $false
$envFile = Join-Path $ProjectRoot '.env'
if (Test-Path $envFile) {
    # فحص اسم/قيمة APP_ENV فقط دون طباعة أي سطر من الملف
    $match = Select-String -Path $envFile -Pattern '^\s*APP_ENV\s*=\s*production\s*$' -Quiet
    if ($match) { $envIsProduction = $true }
}
$preflightArgs = @((Join-Path $ProjectRoot 'scripts\client_preflight.py'))
if ($Production -or $envIsProduction) { $preflightArgs += '--production' }

Write-Output "تشغيل client_preflight..."
& $Python @preflightArgs | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Error "client_preflight FAIL — لن يبدأ الداشبورد. شغّله يدويًا لرؤية البنود."
    exit 1
}
Write-Output "preflight PASS."

# --- التشغيل: localhost فقط (لا فتح على كل الواجهات) + سجلات داخل .runtime\logs ---
$args = @('-m', 'streamlit', 'run', 'dashboard/app.py',
          '--server.address', '127.0.0.1',
          '--server.port', "$Port",
          '--server.headless', 'true')
$proc = Start-Process -FilePath $Python -ArgumentList $args `
    -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog

Set-Content -Path $PidFile -Value $proc.Id -Encoding ascii
Set-Content -Path $PortFile -Value $Port -Encoding ascii

# --- انتظار قصير والتحقق من أن العملية حية والمنفذ يستجيب ---
$deadline = (Get-Date).AddSeconds(30)
$portReady = $false
while ((Get-Date) -lt $deadline) {
    if ($proc.HasExited) { break }
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect('127.0.0.1', $Port, $null, $null)
        if ($async.AsyncWaitHandle.WaitOne(1000) -and $client.Connected) {
            $portReady = $true
            $client.Close()
            break
        }
    } catch { }
    finally { $client.Dispose() }
    Start-Sleep -Milliseconds 500
}

if ($proc.HasExited -or -not $portReady) {
    if (-not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -Confirm:$false }
    Remove-Item $PidFile, $PortFile -Force -Confirm:$false -ErrorAction SilentlyContinue
    Write-Error "فشل بدء الداشبورد — راجع السجل: .runtime\logs\dashboard.err.log"
    exit 1
}

Write-Output "Dashboard started (PID $($proc.Id)) — http://127.0.0.1:$Port"
Write-Output "السجلات: .runtime\logs\dashboard.out.log / dashboard.err.log"
exit 0

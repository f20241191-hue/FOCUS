$root = "C:\Users\ROHIT\OneDrive\Desktop\FOCUS"
$python = Join-Path $root ".venv\Scripts\python.exe"
$stdout = Join-Path $root "backend-stdout.log"
$stderr = Join-Path $root "backend-stderr.log"
$log = Join-Path $root "backend-startup.log"

Set-Location $root

Add-Content $log "[$(Get-Date)] Backend launcher started"

$listener = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue

if ($listener) {
    Add-Content $log "[$(Get-Date)] Port 8000 is already in use. Skipping launch."
    exit
}

try {
    $process = Start-Process -FilePath $python `
        -ArgumentList @("-u", "$root\main.py") `
        -WorkingDirectory $root `
        -WindowStyle Hidden `
        -RedirectStandardOutput $stdout `
        -RedirectStandardError $stderr `
        -PassThru

    Add-Content $log "[$(Get-Date)] Python backend launched. PID: $($process.Id)"
}
catch {
    Add-Content $log "[$(Get-Date)] LAUNCH ERROR: $_"
}

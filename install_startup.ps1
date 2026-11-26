$ErrorActionPreference = 'Stop'
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$PythonW = Join-Path $ProjectDir '.venv\Scripts\pythonw.exe'
$StartupDir = [Environment]::GetFolderPath('Startup')

if (-not (Test-Path $PythonW)) {
    Write-Host 'Virtual environment Python was not found:' -ForegroundColor Red
    Write-Host $PythonW
    Write-Host 'Create .venv and install requirements.txt before running this installer.' -ForegroundColor Yellow
    exit 1
}

$Shell = New-Object -ComObject WScript.Shell
$items = @(
    @{ Name = 'FOCUS Backend'; Script = 'main.py' },
    @{ Name = 'FOCUS Windows Agent'; Script = 'agent.py' }
)
foreach ($item in $items) {
    $shortcutPath = Join-Path $StartupDir ($item.Name + '.lnk')
    $shortcut = $Shell.CreateShortcut($shortcutPath)
    $shortcut.TargetPath = $PythonW
    $shortcut.Arguments = '"' + (Join-Path $ProjectDir $item.Script) + '"'
    $shortcut.WorkingDirectory = $ProjectDir
    $shortcut.Description = $item.Name + ' — starts with Windows login'
    $shortcut.WindowStyle = 7
    $shortcut.Save()
    Write-Host ('Installed startup shortcut: ' + $shortcutPath) -ForegroundColor Green
}
Write-Host ''
Write-Host 'FOCUS Backend and Agent will start at your next Windows sign-in.' -ForegroundColor Green
Write-Host 'The agent retries automatically if the backend is not ready yet.'
Write-Host 'To remove automatic startup, run .\uninstall_startup.ps1'

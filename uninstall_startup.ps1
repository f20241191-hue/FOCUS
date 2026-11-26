$StartupDir = [Environment]::GetFolderPath('Startup')
@('FOCUS Backend.lnk', 'FOCUS Windows Agent.lnk') | ForEach-Object {
    $path = Join-Path $StartupDir $_
    if (Test-Path $path) { Remove-Item $path -Force; Write-Host ('Removed ' + $path) }
}
Write-Host 'FOCUS automatic startup shortcuts removed.'

$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$py = Get-Command py -ErrorAction SilentlyContinue
if ($py) {
    & $py.Source -I -m PyInstaller --noconfirm --clean --onefile --noconsole `
        --name NCU-LibSeat --icon libseat.ico --add-data "web;web" server.py
} else {
    & python -I -m PyInstaller --noconfirm --clean --onefile --noconsole `
        --name NCU-LibSeat --icon libseat.ico --add-data "web;web" server.py
}
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Built: $PSScriptRoot\dist\NCU-LibSeat.exe"

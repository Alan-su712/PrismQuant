# Publish & install PrismQuant Desktop into %LocalAppData%\Programs\PrismQuant
# Ensures standard Medium Integrity Level (0x2000) so Win11 System Tray & AppData work reliably
# even when the git repo folder carries a Low Mandatory Integrity label from sandbox tools.
$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ProjPath = Join-Path $PSScriptRoot "PrismQuantDesktop\PrismQuantDesktop.csproj"
$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\PrismQuant"
$ConfigDir = Join-Path $env:LOCALAPPDATA "PrismQuant\config"

Stop-Process -Name "PrismQuant" -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 500

dotnet publish $ProjPath -c Release -r win-x64 --self-contained false -o $InstallDir -v minimal
if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed with exit code $LASTEXITCODE" }

New-Item -ItemType Directory -Path $ConfigDir -Force | Out-Null
[System.IO.File]::WriteAllText((Join-Path $ConfigDir "repo_root.txt"), $RepoRoot, [System.Text.Encoding]::UTF8)

# Create Start Menu & Desktop shortcuts pointing to Medium-Integrity install
$Wsh = New-Object -ComObject WScript.Shell
foreach ($lnkDir in @(
    [Environment]::GetFolderPath("Desktop"),
    (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs")
)) {
    if (Test-Path $lnkDir) {
        $lnk = $Wsh.CreateShortcut((Join-Path $lnkDir "PrismQuant.lnk"))
        $lnk.TargetPath = Join-Path $InstallDir "PrismQuant.exe"
        $lnk.WorkingDirectory = $InstallDir
        $lnk.IconLocation = Join-Path $InstallDir "Assets\app.ico"
        $lnk.Description = "PrismQuant Institutional Multi-Asset Quant Workstation"
        $lnk.Save()
    }
}

Write-Host "Installed PrismQuant (Medium Integrity) to: $InstallDir"
Write-Host "Linked repository root: $RepoRoot"
Start-Process -FilePath (Join-Path $InstallDir "PrismQuant.exe") -WorkingDirectory $InstallDir

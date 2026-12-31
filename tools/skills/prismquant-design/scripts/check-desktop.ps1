#requires -Version 7.0
# 仅清理本轮创建的编译目录。截图和检查记录留在独立目录。
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../../../..')).ProviderPath
$project = Join-Path $root 'tests/desktop-terminal/TerminalCheck.csproj'
$runtime = Join-Path $root '.runtime'
$build = Join-Path $runtime 'desktop-check.pending'
$out = Join-Path $runtime ('visual-' + [guid]::NewGuid().ToString('N'))

function Assert-LocalDirectory([string]$Path) {
    $dir = Get-Item -LiteralPath $Path -Force
    if (!$dir.PSIsContainer -or $dir.FullName -ne $Path -or ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "验收目录位置有变化，保留现场 $Path"
    }
}

Assert-LocalDirectory $root
if (!(Test-Path -LiteralPath $project -PathType Leaf)) { throw '未找到桌面检查项目' }
if ([IO.DriveInfo]::new([IO.Path]::GetPathRoot($root)).AvailableFreeSpace -lt 10GB) {
    throw '项目所在盘可用空间低于 10 GiB，暂停桌面构建'
}
[void][IO.Directory]::CreateDirectory($runtime)
Assert-LocalDirectory $runtime
if (Test-Path -LiteralPath $build) { throw "已有验收在运行或上次异常中断，请先核对 $build" }
# 不覆盖同名目录。只有成功独占后才进入清理流程。
New-Item -ItemType Directory -Path $build | Out-Null
try {
    New-Item -ItemType Directory -Path $out | Out-Null
    Write-Host "验收记录 $out"
    dotnet build $project -c Release --artifacts-path $build 2>&1 | Tee-Object -LiteralPath "$out/build.log"
    if ($LASTEXITCODE) { throw '桌面构建失败' }
    $check = Join-Path $build 'bin/TerminalCheck/release/TerminalCheck.exe'
    & $check --visual "$out/screens" 2>&1 | Tee-Object -LiteralPath "$out/visual.log"
    if ($LASTEXITCODE) { throw '视觉检查失败，检查截图并复现' }
    & $check 2>&1 | Tee-Object -LiteralPath "$out/terminal.log"
    if ($LASTEXITCODE) { throw '功能检查失败' }
} finally {
    Assert-LocalDirectory $root
    Assert-LocalDirectory $runtime
    Assert-LocalDirectory $build
    if ((Resolve-Path -LiteralPath $build).ProviderPath -ne $build -or
        (Get-ChildItem -LiteralPath $build -Recurse -Force -Attributes ReparsePoint | Select-Object -First 1)) {
        throw "编译目录中出现链接或路径变化，保留现场 $build"
    }
    Remove-Item -LiteralPath $build -Recurse -Force
}

param(
    [string]$OutputEngineDir = (Join-Path $PSScriptRoot "publish-selfcontained\engine"),
    [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path,
    [string]$PythonVersion = "3.12.8"
)

$ErrorActionPreference = "Stop"

Write-Host "[embedded-engine] Preparing standalone Python $PythonVersion runtime -> $OutputEngineDir"
if (Test-Path $OutputEngineDir) {
    Remove-Item -Path $OutputEngineDir -Recurse -Force
}
New-Item -ItemType Directory -Path $OutputEngineDir -Force | Out-Null

$tempDir = Join-Path ([System.IO.Path]::GetTempPath()) ("pq_embed_" + [Guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tempDir -Force | Out-Null

try {
    $embedZip = Join-Path $tempDir "python-$PythonVersion-embed-amd64.zip"
    $embedUrl = "https://www.python.org/ftp/python/$PythonVersion/python-$PythonVersion-embed-amd64.zip"
    Write-Host "[embedded-engine] Downloading $embedUrl"
    Invoke-WebRequest -Uri $embedUrl -OutFile $embedZip
    Expand-Archive -Path $embedZip -DestinationPath $OutputEngineDir -Force
    Get-ChildItem -Path $OutputEngineDir -Recurse -File -ErrorAction SilentlyContinue |
        Unblock-File -ErrorAction SilentlyContinue

    # Enable site-packages in embedded Python (python312._pth)
    $pthFile = Get-ChildItem -Path $OutputEngineDir -Filter "python*._pth" | Select-Object -First 1
    if (-not $pthFile) {
        throw "Failed to locate python*._pth in $OutputEngineDir"
    }
    $pthLines = Get-Content -Path $pthFile.FullName -Encoding ASCII | ForEach-Object {
        if ($_ -match '^#\s*import\s+site') { "import site" } else { $_ }
    }
    if (-not ($pthLines -contains "Lib\site-packages")) {
        $pthLines = @($pthLines[0], "Lib\site-packages") + @($pthLines | Select-Object -Skip 1)
    }
    Set-Content -Path $pthFile.FullName -Value $pthLines -Encoding ASCII

    $sitePkg = Join-Path $OutputEngineDir "Lib\site-packages"
    New-Item -ItemType Directory -Path $sitePkg -Force | Out-Null

    $getPip = Join-Path $tempDir "get-pip.py"
    Write-Host "[embedded-engine] Bootstrapping pip inside embedded runtime"
    Invoke-WebRequest -Uri "https://bootstrap.pypa.io/get-pip.py" -OutFile $getPip

    $pyExe = Join-Path $OutputEngineDir "python.exe"
    $origTemp = $env:TEMP
    $origTmp = $env:TMP
    $origTmpDir = $env:TMPDIR
    $origRtDir = $env:PRISMQUANT_RUNTIME_DIR
    $pyTmpDir = $tempDir
    $fallbackPyTmp = $null
    $pushed = $false

    try {
        # Verify the newly unpacked python.exe can actually write to $tempDir (guards against C:\Temp ACL/AV blocks
        # that otherwise make Python tempfile fall back to RepoRoot cwd and recurse into pip-install-*).
        & $pyExe -c "import os, sys; p = os.path.join(sys.argv[1], '__pq_w.tmp');
try:
    f = open(p, 'w'); f.write('1'); f.close(); os.unlink(p)
except OSError:
    sys.exit(1)" $pyTmpDir
        if ($LASTEXITCODE -ne 0) {
            $engineParent = Split-Path -Parent $OutputEngineDir
            $fallbackPyTmp = Join-Path $engineParent ("_pq_embed_tmp_" + [Guid]::NewGuid().ToString("N"))
            New-Item -ItemType Directory -Path $fallbackPyTmp -Force | Out-Null
            $pyTmpDir = $fallbackPyTmp
            Write-Host "[embedded-engine] TEMP not writable by embedded python; using isolated build scratch -> $pyTmpDir"
        }

        $env:TEMP = $pyTmpDir
        $env:TMP = $pyTmpDir
        $env:TMPDIR = $pyTmpDir
        Push-Location $pyTmpDir
        $pushed = $true

        & $pyExe $getPip --no-warn-script-location --no-cache-dir
        if ($LASTEXITCODE -ne 0) { throw "get-pip.py failed with exit code $LASTEXITCODE" }

        # Stage only package sources so pip never scans or copies .runtime/, .venv/, desktop-win/, or data trees.
        $srcStage = Join-Path $pyTmpDir "pkg_src"
        New-Item -ItemType Directory -Path $srcStage -Force | Out-Null
        foreach ($topFile in @("pyproject.toml", "README.md", "LICENSE")) {
            $srcFile = Join-Path $RepoRoot $topFile
            if (Test-Path $srcFile) { Copy-Item -Path $srcFile -Destination $srcStage -Force }
        }
        foreach ($pkgDir in @("quant_system", "prismquant", "docs")) {
            $srcPkg = Join-Path $RepoRoot $pkgDir
            if (Test-Path $srcPkg) {
                $dstPkg = Join-Path $srcStage $pkgDir
                & robocopy $srcPkg $dstPkg /E /XD __pycache__ .pytest_cache /XF *.pyc *.pyo /NFL /NDL /NJH /NJS /NP | Out-Null
                if ($LASTEXITCODE -ge 8) { throw "robocopy failed for $pkgDir with exit code $LASTEXITCODE" }
            }
        }
        $stagedDocs = Join-Path $srcStage "docs"
        if (Test-Path $stagedDocs) {
            foreach ($docsDst in @((Join-Path $OutputEngineDir "docs"), (Join-Path $sitePkg "docs"))) {
                & robocopy $stagedDocs $docsDst /E /NFL /NDL /NJH /NJS /NP | Out-Null
                if ($LASTEXITCODE -ge 8) { throw "robocopy docs failed for $docsDst with exit code $LASTEXITCODE" }
            }
        }

        Write-Host "[embedded-engine] Installing PrismQuant package (with polymarket extra) from clean stage"
        & $pyExe -m pip install --prefer-binary --no-warn-script-location --no-cache-dir "setuptools>=77"
        if ($LASTEXITCODE -ne 0) { throw "pip install setuptools failed with exit code $LASTEXITCODE" }
        & $pyExe -m pip install --prefer-binary --no-build-isolation --no-warn-script-location --no-cache-dir "${srcStage}[polymarket]"
        if ($LASTEXITCODE -ne 0) { throw "pip install PrismQuant[polymarket] failed with exit code $LASTEXITCODE" }

        # 本地构建来源会暴露临时绝对路径。同步清理安装清单，保留包名、版本和依赖。
        $metadata = @(Get-ChildItem -LiteralPath $sitePkg -Directory -Filter 'prismquant_os-*.dist-info')
        if ($metadata.Count -ne 1) { throw '内置引擎的安装清单不唯一' }
        $origin = Join-Path $metadata[0].FullName 'direct_url.json'
        $record = Join-Path $metadata[0].FullName 'RECORD'
        if (Test-Path -LiteralPath $origin) { Remove-Item -LiteralPath $origin }
        $lines = [IO.File]::ReadAllLines($record) | Where-Object {
            $_ -notlike '*/direct_url.json,*' -and $_ -notlike '*/__pycache__/*.pyc,*' -and
                $_ -notlike '../../Scripts/*'
        }
        [IO.File]::WriteAllLines($record, [string[]]$lines, [Text.UTF8Encoding]::new($false))

        # Slim down: remove pip/wheel scripts and bytecode bloat (keep setuptools for runtime compat)
        Write-Host "[embedded-engine] Slimming embedded runtime"
        $cleanupDirs = @(
            (Join-Path $OutputEngineDir "Scripts"),
            (Join-Path $sitePkg "pip"),
            (Join-Path $sitePkg "wheel")
        )
        foreach ($cd in $cleanupDirs) {
            if (Test-Path $cd) { Remove-Item -Path $cd -Recurse -Force -ErrorAction SilentlyContinue }
        }
        Get-ChildItem -Path $sitePkg -Directory -Filter "__pycache__" -Recurse -ErrorAction SilentlyContinue |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        Get-ChildItem -Path $sitePkg -File -Include "*.pyc","*.pyo" -Recurse -ErrorAction SilentlyContinue |
            Remove-Item -Force -ErrorAction SilentlyContinue

        # Deep self-check AFTER slimming so any broken deletion fails the build immediately
        Write-Host "[embedded-engine] Running post-slim deep self-check"
        $probeRt = Join-Path $pyTmpDir "rt_probe"
        New-Item -ItemType Directory -Path $probeRt -Force | Out-Null
        $env:PRISMQUANT_RUNTIME_DIR = $probeRt
        & $pyExe -B -c "import os, duckdb, numpy, scipy, sklearn, cryptography, eth_account, quant_system.dashboard.server, quant_system.research_os.service, quant_system.prediction.deribit_options_pricer, quant_system.ops.init_supervisor as sup; exp = os.path.normcase(os.path.abspath(os.path.join(os.environ['PRISMQUANT_RUNTIME_DIR'], 'quant_system'))); got = os.path.normcase(os.path.abspath(str(sup.runtime_dir()))); assert got == exp, f'{got} != {exp}'; print('POST_SLIM_EMBEDDED_OK', sup.runtime_dir())"
        $chkCode = $LASTEXITCODE
        if ($chkCode -ne 0) { throw "Post-slim embedded engine deep self-check failed with exit code $chkCode" }
    }
    finally {
        if ($pushed) { Pop-Location }
        $env:TEMP = $origTemp
        $env:TMP = $origTmp
        if ($null -eq $origTmpDir) { Remove-Item Env:TMPDIR -ErrorAction SilentlyContinue } else { $env:TMPDIR = $origTmpDir }
        if ($null -eq $origRtDir) { Remove-Item Env:PRISMQUANT_RUNTIME_DIR -ErrorAction SilentlyContinue } else { $env:PRISMQUANT_RUNTIME_DIR = $origRtDir }
        if ($fallbackPyTmp -and (Test-Path $fallbackPyTmp)) {
            Remove-Item -Path $fallbackPyTmp -Recurse -Force -ErrorAction SilentlyContinue
        }
    }

    $pyprojectPath = Join-Path $RepoRoot "pyproject.toml"
    $pyprojectRaw = if (Test-Path $pyprojectPath) { Get-Content -Path $pyprojectPath -Raw -Encoding UTF8 } else { "" }
    $verMatch = [regex]::Match($pyprojectRaw, '(?m)^\s*version\s*=\s*"([^"]+)"')
    if (-not $verMatch.Success) {
        throw "Failed to parse package version from $pyprojectPath"
    }
    $pkgVersion = $verMatch.Groups[1].Value.Trim()

    $meta = [ordered]@{
        package_version = $pkgVersion
        version         = $pkgVersion
        python_version  = $PythonVersion
        bundled_at_utc  = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    } | ConvertTo-Json -Depth 3
    $metaPath = Join-Path $OutputEngineDir "PRISMQUANT_EMBEDDED.json"
    [System.IO.File]::WriteAllText($metaPath, $meta, [System.Text.UTF8Encoding]::new($false))

    $totalMb = [Math]::Round(((Get-ChildItem -Path $OutputEngineDir -Recurse -File | Measure-Object -Property Length -Sum).Sum / 1MB), 1)
    Write-Host "[embedded-engine] SUCCESS · size=$totalMb MB · output=$OutputEngineDir"
}
finally {
    if (Test-Path $tempDir) {
        Remove-Item -Path $tempDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

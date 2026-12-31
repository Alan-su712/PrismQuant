# 在发布桌面端前生成官方组件与随包运行时。运行桌面端无需安装开发工具。
param(
    [string]$JdkHome = $env:JAVA_HOME,
    [string]$GradlePath = 'gradle.bat'
)
$ErrorActionPreference = 'Stop'
if (!$JdkHome -or !(Test-Path -LiteralPath "$JdkHome/bin/jlink.exe") -or
    !(Select-String -LiteralPath "$JdkHome/release" -Pattern '^JAVA_VERSION="25[."]' -Quiet)) {
    throw '请指定 25 版开发工具包路径。'
}
Push-Location $PSScriptRoot
try {
    & $GradlePath --max-workers 3 bundle
    if ($LASTEXITCODE) { throw '桌面组件编译失败。' }
    if (!(Test-Path -LiteralPath 'build/jre/bin/java.exe')) {
        & "$JdkHome/bin/jlink.exe" --add-modules 'java.desktop,java.logging,java.management,jdk.unsupported,jdk.crypto.ec,jdk.charsets,java.net.http,java.naming,jdk.localedata' --include-locales 'en,zh,ja,ko,de,fr,es' --strip-debug --no-header-files --no-man-pages --compress=zip-6 --output build/jre
        if ($LASTEXITCODE) { throw '运行时生成失败。' }
    }
}
finally { Pop-Location }

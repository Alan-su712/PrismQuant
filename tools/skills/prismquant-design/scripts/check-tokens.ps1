# 从仓库根目录执行，不读取实际账户或运行配置。
$ErrorActionPreference = 'Stop'
$desktop = 'desktop-win/PrismQuantDesktop'
$design = Get-Content -LiteralPath 'DESIGN.md' -Raw
$theme = Get-Content -LiteralPath "$desktop/Services/WorkstationTheme.cs" -Raw
$issues = [Collections.Generic.List[string]]::new()
if (!$design.Contains('账户栏单行高 32，入口最小宽 88') -or !$theme.Contains('BottomBar = 32, BottomItem = 88')) {
    $issues.Add('账户栏尺寸与规范不符')
}
foreach ($entry in [regex]::Matches($design, '(?m)^  ([a-z]+):(?:\r?\n    fontFamily: [^\r\n]+\r?\n    fontSize:)? (\d+)px\r?$')) {
    $name = $entry.Groups[1].Value
    $value = $entry.Groups[2].Value
    if ($name -in 'small', 'medium', 'dialog') {
        $step = if ($name -eq 'small') { 'Unit' } elseif ($name -eq 'medium') { 'PanelRadius' } else { 'DialogRadius' }
        if ($theme -notmatch "\b$name = new\($step\)") { $issues.Add("圆角 $name 未引用 $step") }
        $name = $step
    }
    if ($theme -notmatch "\b$name = $value\b") { $issues.Add("尺寸 $name 与规范不符") }
}
foreach ($color in [regex]::Matches($design, '(?m)^  [a-z-]+: "(#[0-9A-F]{6})"')) {
    if (!$theme.Contains($color.Groups[1].Value)) { $issues.Add("主题中缺少 $($color.Groups[1].Value)") }
}
foreach ($color in '#202020', '#272727', '#F3F3F3', '#FAFAFA', '#1AE1E6EB', '#268C8C8C', '#42E1E6EB', '#568C8C8C') {
    if (!$design.Contains($color) -or !$theme.Contains($color)) { $issues.Add("工作台纯色令牌 $color 不一致") }
}
if (!$design.Contains('MenuInset') -or !$theme.Contains('MenuInset = new(Unit, 0)')) { $issues.Add('菜单行留白与规范不符') }
if (!$design.Contains('184 宽') -or !$theme.Contains('Navigation = 184')) { $issues.Add('展开导航宽度与规范不符') }
foreach ($key in 'WorkspaceTintBrush', 'SurfacePageBrush', 'SurfaceGroupBrush', 'BorderGroupBrush', 'SurfacePanelBrush', 'SurfaceBarBrush', 'SurfaceFieldBrush', 'SurfaceHoverBrush', 'SurfaceSelectedBrush') {
    if (!$design.Contains($key) -or !$theme.Contains('Palette("' + $key + '"')) { $issues.Add("材质令牌 $key 缺少规范或画刷") }
}
if (!$design.Contains('亚克力深度') -or !$theme.Contains('tint += AcrylicDepth - 50') -or !$theme.Contains('int tint = dark ? 88 : 152')) {
    $issues.Add('亚克力深度与规范不符')
}
$paths = @("$desktop/Controls", "$desktop/Dialogs", "$desktop/Views")
$files = @(Get-ChildItem -Path $paths -Recurse -File -Filter '*.cs') +
    @(Get-ChildItem -Path $desktop -File -Filter 'MainWindow*.cs') +
    @(Get-Item -LiteralPath "$desktop/Services/UiFactory.cs")
# 允许零值、细线端点半径以及按几何量计算的尺寸。
$literal = '\b(?:FontSize|(?:Item|Line|Row|Column)?Spacing)\s*=\s*[1-9]|\b(?:Min)?Height\s*=\s*(?:24|28|32|36|40|44|48)\b|new CornerRadius\((?:[3-9]|\d{2,})\)'
foreach ($hit in ($files | Select-String -Pattern $literal)) {
    if ($hit.Path.EndsWith('UiFactory.cs') -and $hit.Line -match 'new Canvas \{ Width = 32, Height = 32 \}') { continue }
    $issues.Add("$($hit.Filename) 第 $($hit.LineNumber) 行应使用共享标尺")
}
if ($issues.Count) { $issues | Write-Output; throw '界面标尺检查失败' }
Write-Output "设计令牌与桌面标尺检查通过，检查了 $($files.Count) 个界面文件。"

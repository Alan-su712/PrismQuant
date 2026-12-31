"""Windows 真·原生 .NET 10 Avalonia 11 + Skia 机构级量化桌面端（PrismQuant.exe）工程完整性与零 Web 套壳契约测试。"""

from __future__ import annotations

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[2]
DESKTOP_WIN = ROOT / "desktop-win" / "PrismQuantDesktop"


def test_native_avalonia_project_structure_and_zero_web_wrapper() -> None:
    """校验 100% 纯原生 Avalonia 11 + Skia GPU 桌面端：零 WebView2、零 HTML/CSS/JS、零开发机硬编码路径。"""
    csproj = (DESKTOP_WIN / "PrismQuantDesktop.csproj").read_text(encoding="utf-8")
    assert "<TargetFramework>net10.0-windows" in csproj
    assert "<AssemblyName>PrismQuant</AssemblyName>" in csproj
    assert 'PackageReference Include="Avalonia"' in csproj
    assert 'PackageReference Include="Avalonia.Skia"' in csproj
    assert 'PackageReference Include="FluentAvaloniaUI"' in csproj
    assert "Microsoft.Web.WebView2" not in csproj
    assert not (ROOT / "desktop-tauri").exists()

    ico = DESKTOP_WIN / "Assets" / "app.ico"
    assert ico.is_file() and ico.stat().st_size > 1000

    for rel in (
        "Program.cs",
        "App.axaml",
        "App.axaml.cs",
        "MainWindow.cs",
        "app.manifest",
        "Themes/FluentIcons.axaml",
        "Themes/WorkstationStyles.axaml",
        "Controls/KlineChartControl.cs",
        "Controls/LineChartControl.cs",
        "Controls/SkiaMarketGrid.cs",
        "Controls/SkiaMarketHeatmap.cs",
        "Controls/SkiaMetricBars.cs",
        "Controls/SkiaDonutGauge.cs",
        "Controls/SkiaMatrixHeatmap.cs",
        "Controls/SkiaHistogramChart.cs",
        "Controls/SkiaRadarChart.cs",
        "Controls/PrismDatePicker.cs",
        "Controls/MiniTickerWindow.cs",
        "Controls/TearOffWindow.cs",
        "Controls/SkiaResonanceCanvas.cs",
        "Controls/LumenSpotlightWindow.cs",
        "Controls/LumenTimeMachineControl.cs",
        "Controls/LumenCopilotDrawer.cs",
        "Services/DesktopPaths.cs",
        "Services/BackendEndpointService.cs",
        "Services/BackendEventStreamService.cs",
        "Services/EngineGuardianService.cs",
        "Services/WorkspaceManagerService.cs",
        "Services/AudioRadarService.cs",
        "Services/GlobalHotkeyService.cs",
        "Services/MotionEngine.cs",
        "Services/NativeWindowChrome.cs",
        "Services/BackendHostService.cs",
        "Services/PrismApiClient.cs",
        "Services/FontManagerService.cs",
        "Services/LocaleService.cs",
        "Services/LocaleDictionary.cs",
        "Services/WatchlistService.cs",
        "Services/TrayHostService.cs",
        "Services/DesktopCacheService.cs",
        "Services/BackgroundWarmupService.cs",
        "Services/ModalBlurHost.cs",
        "Services/CryptoLiveStreamService.cs",
        "Services/UiFactory.cs",
        "Services/WorkstationHost.cs",
        "Dialogs/LoginWindow.cs",
        "Dialogs/KillResumeDialog.cs",
        "Dialogs/CodeViewerDialog.cs",
        "Dialogs/PrismDialog.cs",
        "Views/HomeView.cs",
        "Views/LumenMissionControlView.cs",
        "Views/MarketView.cs",
        "Views/TradeView.cs",
        "Views/Trade/OptionsChainPanel.cs",
        "Views/CryptoView.cs",
        "Views/ResearchView.cs",
        "Views/Research/InstitutionalResearchPanel.cs",
        "Views/PredictionView.cs",
        "Views/RiskVaultView.cs",
        "Views/JournalView.cs",
        "Views/SettingsView.cs",
    ):
        assert (DESKTOP_WIN / rel).is_file(), f"missing native Avalonia source: {rel}"

    # 确认 15 大全量设置分区全部到位（已砍掉 lab 实验功能，并拆分美股券商与加密交易平台）
    settings_cs = (DESKTOP_WIN / "Views" / "SettingsView.cs").read_text(encoding="utf-8")
    for sec in (
        "general",
        "tradfi-broker",
        "crypto-exchange",
        "llm",
        "strategy",
        "crypto-ops",
        "prediction",
        "risk",
        "alerts",
        "engine",
        "security-vault",
        "agent-hub",
        "developer",
        "manuals",
        "about",
    ):
        assert f'"{sec}"' in settings_cs, f"missing settings section: {sec}"
    assert '"lab"' not in settings_cs, "lab section must remain removed"

    # 确认零原生 Win32 MessageBox.Show 且零开发机路径硬编码
    for cs_file in DESKTOP_WIN.rglob("*.cs"):
        if "obj" in cs_file.parts or "bin" in cs_file.parts:
            continue
        text = cs_file.read_text(encoding="utf-8")
        assert "MessageBox.Show(" not in text, f"native MessageBox found in {cs_file}"
        assert r"F:\PrismQuant" not in text, f"hardcoded dev path found in {cs_file}"

    # 100% 纯原生 Skia：彻底消灭 HTML / JS / CSS
    assert list(DESKTOP_WIN.rglob("*.html")) == []
    assert list(DESKTOP_WIN.rglob("*.js")) == []
    assert list(DESKTOP_WIN.rglob("*.css")) == []


def test_native_avalonia_uses_real_security_and_csrf_endpoints() -> None:
    """校验原生客户端使用真实 X-PrismQuant-Token 与 /api/kill、/api/resume 安全路由。"""
    api_cs = (DESKTOP_WIN / "Services" / "PrismApiClient.cs").read_text(encoding="utf-8")
    kill_cs = (DESKTOP_WIN / "Dialogs" / "KillResumeDialog.cs").read_text(encoding="utf-8")
    assert "X-PrismQuant-Token" in api_cs
    assert "BackendEndpointService.CurrentBaseUrl" in api_cs
    assert '"/api/kill"' in kill_cs
    assert '"/api/resume"' in kill_cs
    assert "/api/control/kill" not in kill_cs


def test_native_avalonia_skia_acrylic_dpi_and_institutional_contracts() -> None:
    """防回归校验：PerMonitorV2 4K DPI、Skia 零拷贝表格、机构级 EMS/PMS/RMS/对账/期权/Carry/CLOB 接入。"""
    manifest = (DESKTOP_WIN / "app.manifest").read_text(encoding="utf-8")
    assert "PerMonitorV2" in manifest
    program_cs = (DESKTOP_WIN / "Program.cs").read_text(encoding="utf-8")
    assert "SetProcessDpiAwarenessContext" in program_cs
    assert "WinUIComposition" in program_cs

    chrome_cs = (DESKTOP_WIN / "Services" / "NativeWindowChrome.cs").read_text(encoding="utf-8")
    assert "DWMSBT_TRANSIENTWINDOW = 3" in chrome_cs
    assert "WindowTransparencyLevel.AcrylicBlur" in chrome_cs

    grid_cs = (DESKTOP_WIN / "Controls" / "SkiaMarketGrid.cs").read_text(encoding="utf-8")
    assert "ISkiaSharpApiLeaseFeature" in grid_cs
    assert "ICustomDrawOperation" in grid_cs

    motion_cs = (DESKTOP_WIN / "Services" / "MotionEngine.cs").read_text(encoding="utf-8")
    assert "PlayIconMicroAnimation" in motion_cs
    assert "PlayDrawerSlide" in motion_cs
    assert "PlayRailPillSlide" in motion_cs
    assert "PlayCommandPaletteIn" in motion_cs

    locale_cs = (DESKTOP_WIN / "Services" / "LocaleService.cs").read_text(encoding="utf-8")
    assert "public static string Tr(" in locale_cs
    assert '(" 点", " pts")' not in locale_cs

    # 机构级 RMS + 欧拉风险分解 + 实时对账中心
    risk_cs = (DESKTOP_WIN / "Views" / "RiskVaultView.cs").read_text(encoding="utf-8")
    vault_cs = (DESKTOP_WIN / "Controls" / "VaultPane.cs").read_text(encoding="utf-8")
    assert "new VaultPane(_host)" in risk_cs and 'data.GetObj("vault")' in vault_cs
    assert '"/api/risk/portfolio-analytics"' in risk_cs
    assert '"/api/reconcile/status"' in risk_cs
    assert '"/api/reconcile/run"' in risk_cs
    assert "euler_risk_contributions" in risk_cs

    # 机构级 EMS + 期权链 + 滑点预检
    trade_cs = (DESKTOP_WIN / "Views" / "TradeView.cs").read_text(encoding="utf-8")
    assert '"/api/terminal/order-preview"' in trade_cs
    # 终端提交只开放已实现的单型。只挂单和分时单可以预演，不能在桌面当作可成交委托。
    assert 'string type = _limitSelected ? "LIMIT" : "MARKET";' in trade_cs
    assert 'type is not ("MARKET" or "LIMIT")' in trade_cs
    assert 'tif = "GTC", post_only = false, reduce_only = false' in trade_cs
    assert 'if (_market == "crypto" && _mode == "live" && type != "LIMIT")' in trade_cs
    assert '"POST_ONLY"' not in trade_cs and '"TWAP"' not in trade_cs
    assert "OptionsChainPanel" in trade_cs

    # 机构级加密 Carry + 多所代理透传 WS
    crypto_cs = (DESKTOP_WIN / "Views" / "CryptoView.cs").read_text(encoding="utf-8")
    assert '"/api/crypto/carry-overview"' in crypto_cs
    ws_cs = (DESKTOP_WIN / "Services" / "CryptoLiveStreamService.cs").read_text(encoding="utf-8")
    assert "fstream.binance.com" in ws_cs
    # 行情流只认已核准的本机代理。代理变更后，旧连接必须失效。
    proxy_cs = (DESKTOP_WIN / "Services" / "MarketProxy.cs").read_text(encoding="utf-8")
    assert "string pin = MarketProxy.Read();" in ws_cs
    assert "socket.Options.Proxy = new WebProxy(pin, false);" in ws_cs
    assert "WatchProxyAsync(pin, timeout)" in ws_cs and "MarketProxy.Read() != pin" in ws_cs
    assert "connection.Cancel();" in ws_cs and "BackendEndpointService.ProxyUrl" not in ws_cs
    assert 'value != $"http://127.0.0.1:{uri.Port}"' in proxy_cs and "throw new IOException" in proxy_cs

    # 机构级研究治理（Multi-Pod / 假说注册表 / Execution Alpha / 双轨漂移 & AltData）
    inst_cs = (DESKTOP_WIN / "Views" / "Research" / "InstitutionalResearchPanel.cs").read_text(encoding="utf-8")
    assert '"/api/research/multi-pod/blueprint"' in inst_cs
    assert '"/api/research/hypotheses"' in inst_cs
    assert '"/api/research/route-b/execution-alpha' in inst_cs
    assert '"/api/research/paper-drift/dual' in inst_cs
    assert '"/api/research/altdata/status"' in inst_cs

    # 预测市场 CLOB 真实深度预演 & 校准回测
    pred_cs = (DESKTOP_WIN / "Views" / "PredictionView.cs").read_text(encoding="utf-8")
    assert '"/api/prediction/clob-preview"' in pred_cs
    assert '"/api/prediction/backtest"' in pred_cs
    assert '"/api/prediction/ledger/archive-v2"' in pred_cs


def test_native_avalonia_full_english_i18n_and_health_probe() -> None:
    """防回归校验：后端探活校验 /api/auth/status JSON、全站弹窗接入 LocaleService、SSE 推送流与原子落盘。"""
    backend_cs = (DESKTOP_WIN / "Services" / "BackendHostService.cs").read_text(encoding="utf-8")
    assert "/api/auth/status" in backend_cs
    assert "GET /api/health HTTP/1.1" not in backend_cs
    assert "DesktopPaths.AppendRotatingLog" in backend_cs
    assert "EnsureFullStackReadyAsync" in backend_cs
    assert "--all-markets --no-open" in backend_cs

    guardian_cs = (DESKTOP_WIN / "Services" / "EngineGuardianService.cs").read_text(encoding="utf-8")
    assert "AutoStartFullStack" in guardian_cs
    assert "AutoHealOnDrop" in guardian_cs
    assert "KeepEngineAliveOnExit" in guardian_cs

    # Win11 原生系统托盘 (System.Windows.Forms.NotifyIcon) + 关闭三态确认弹窗 + 托盘气泡提示
    app_cs = (DESKTOP_WIN / "App.axaml.cs").read_text(encoding="utf-8")
    assert "NativeWin32TrayIcon" in app_cs
    assert (DESKTOP_WIN / "Services" / "NativeWin32TrayIcon.cs").is_file()
    native_tray_cs = (DESKTOP_WIN / "Services" / "NativeWin32TrayIcon.cs").read_text(encoding="utf-8")
    assert "NotifyIcon" in native_tray_cs
    assert "ShowBalloonTip" in native_tray_cs
    assert (DESKTOP_WIN / "Dialogs" / "CloseConfirmDialog.cs").is_file()
    assert (DESKTOP_WIN / "Controls" / "TrayBalloonToast.cs").is_file()
    tray_cs = (DESKTOP_WIN / "Services" / "TrayHostService.cs").read_text(encoding="utf-8")
    assert "CloseAction" in tray_cs
    main_cs = (DESKTOP_WIN / "MainWindow.cs").read_text(encoding="utf-8")
    assert "CloseConfirmDialog" in main_cs
    assert "TrayBalloonToast" in main_cs

    sse_cs = (DESKTOP_WIN / "Services" / "BackendEventStreamService.cs").read_text(encoding="utf-8")
    assert "/api/stream/events" in sse_cs

    login_cs = (DESKTOP_WIN / "Dialogs" / "LoginWindow.cs").read_text(encoding="utf-8")
    assert '_submitBtn.Content = "登  录";' not in login_cs
    assert '_submitBtn.Content = "验证中…";' not in login_cs
    assert "LocaleService.TranslateError(" in login_cs

    for dlg in ("KillResumeDialog.cs", "PrismDialog.cs", "CodeViewerDialog.cs"):
        txt = (DESKTOP_WIN / "Dialogs" / dlg).read_text(encoding="utf-8")
        assert "LocaleService.ApplyToTree(this)" in txt, f"{dlg} missing LocaleService.ApplyToTree"

    dict_cs = (DESKTOP_WIN / "Services" / "LocaleDictionary.cs").read_text(encoding="utf-8")
    assert "由于目标计算机积极拒绝，无法连接" in dict_cs
    assert "DesktopCacheService" in (DESKTOP_WIN / "Views" / "ResearchView.cs").read_text(encoding="utf-8")
    assert "BackgroundWarmupService" in (DESKTOP_WIN / "MainWindow.cs").read_text(encoding="utf-8")

# PrismQuant Native Windows 11 Desktop (`v0.41.0 Preview` · Lumen OS 2.0)

> **Public Preview**: The Windows 11 native desktop client ships alongside `PrismQuant v0.41.0` as an actively evolving **Public Preview** (not final GA). Feedback and issue reports are welcomed!

**100% native Windows 11 institutional multi-asset quant workstation** built with **C# .NET 10 + Avalonia 11.3.23 + Skia GPU 120fps + FluentAvaloniaUI** — **zero web-shell wrapper** (`95` source files / `49,753` LOC / `17` embedded assets).

## Download & Install (Recommended)

Download directly from [GitHub Releases (`v0.41.0`)](https://github.com/Alan-su712/PrismQuant/releases/tag/v0.41.0):

| Package | Audience | Notes |
| --- | --- | --- |
| **`PrismQuant-Setup-v0.41.0-Preview-win-x64.exe`** *(Recommended)* | Standard Windows 10/11 x64 users | Self-contained Inno Setup 6 installer (**zero .NET 10 runtime prerequisite**), Start Menu & Desktop shortcuts, clean uninstall |
| **`PrismQuant-Windows-x64-Preview.zip`** | Developers / portable setups | Lightweight framework-dependent portable archive (requires .NET 10 Desktop Runtime) |

## Highlights (`v0.41.0 Preview` · Lumen OS 2.0)
- **Win11 Fluent 2 & Calibrated Acrylic / Mica**: PerMonitorV2 4K vector rendering, selectable typography (`Segoe UI Variable` / `MiSans` / `Microsoft YaHei UI`), high-contrast dark & translucent light acrylic themes, 120fps Skia GPU motion engine, `ModalBlurHost` glass dialogs, native system tray persistence, and single-instance `Mutex`.
- **Lumen OS 2.0 Desktop Exclusives**:
  - **Tri-Market Resonance Mission Control Wall** (`LumenMissionControlView` + `SkiaResonanceCanvas`)
  - **Live-Context AI Copilot Drawer** (`LumenCopilotDrawer` → `POST /api/copilot/chat`)
  - **Spotlight Command & Order Preview** (`LumenSpotlightWindow`, `Ctrl+K`)
  - **Zero-Dependency PCM Trading Floor Audio Radar** (`AudioRadarService`)
  - **Monte Carlo Empirical Block Bootstrap Stress Lab** (`MonteCarloLabPanel`)
- **Full-Parity Multi-Asset Modules**:
  - **Overview & Market Analytics**: Domain-isolated US/Crypto status (`PAPER` / `LIVE` pills), US 12-sector heatmap, Crypto sector matrix, H19 Top-20 leaderboard.
  - **Charts & Trading Terminal**: Acrylic-adapted **TradingView Lightweight Charts v5**, 160+ US/Crypto symbol annotations (including `SPCX -> SpaceX` and tokenized equity perps), US L1 NBBO vs Crypto L2 order books, right-click customizable watchlist.
  - **Quant Research OS & Shadow Approval**: 6 research sub-modules with parameter-keyed local pre-warm caching, 7-stage live progress polling, and **Shadow-to-Live candidate human approval** (`POST /api/research/shadow/decide-candidate`).
  - **17-Section Settings Studio**: Scoped Patch saving (90-day left-track freeze safe), **12 authentic official venue PNG logos** (5 US brokers incl. Moomoo OpenD + 7 Crypto exchanges + Polymarket), **Charles Schwab 7-day OAuth2 token countdown**, dynamic 2026 flagship LLM presets, Windows native `.py` strategy file picker, 69 Developer Control Center parameters, and native Markdown manual & changelog viewer.

## Build Installer & Portable Binary Locally (Windows, .NET 10 SDK)
```powershell
cd desktop-win

# Portable build (framework-dependent)
dotnet publish PrismQuantDesktop\PrismQuantDesktop.csproj -c Release -r win-x64 --self-contained false -o publish

# Self-contained build + Inno Setup 6 Installer (.exe)
dotnet publish PrismQuantDesktop\PrismQuantDesktop.csproj -c Release -r win-x64 --self-contained true -o publish-selfcontained
iscc installer\PrismQuant.iss
```
Output:
- Portable executable: `desktop-win\publish\PrismQuant.exe`
- Windows Setup installer: `desktop-win\installer\out\PrismQuant-Setup-v0.41.0-Preview-win-x64.exe`

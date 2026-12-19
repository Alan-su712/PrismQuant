# PrismQuant Institutional Windows Desktop (`PrismQuant.exe`)

**100% pure native Windows 11 institutional multi-asset quant workstation** built with **C# .NET 10 + Avalonia 11 + Skia GPU + Fluent 2** — **zero HTML, zero CSS, zero JavaScript, zero WebView2/Electron wrapper**.

## Highlights
- **True Windows 11 Native Skia GPU Architecture**: Win32 DWM Acrylic/Mica backdrop (`WinUIComposition`), PerMonitorV2 4K DPI, zero-copy `ISkiaSharpApiLeaseFeature` charts & market grids, native system tray resident, and single-instance `Mutex`.
- **Multi-Asset Institutional Coverage**:
  - **US Equities & Options**: Multi-broker routing (Schwab / IBKR / Alpaca / Tradier), L1 NBBO, Options Chain & Greeks / IV Skew / VRP surface, SEC Form 4 & 8-K AltData monitor.
  - **Crypto Spot, Perps & Delta-Neutral Carry**: Multi-venue WebSocket feeds (Binance USD-M Perps / OKX / Bybit / Hyperliquid) with proxy passthrough, Funding Rate & Basis Carry workbench, Alpha-X execution engine.
  - **Prediction Markets (Polymarket CLOB + Deribit)**: Real CLOB depth & effective-edge preview (`/api/prediction/clob-preview`), historical calibration backtest & reliability curve, combinatorial arbitrage scanner, and EIP-712 live gates.
- **Institutional EMS, PMS & RMS**:
  - Advanced Order Ticket (`MARKET`, `LIMIT`, `STOP_LIMIT`, `POST_ONLY`, `TWAP`, `VWAP`, `TIF`, `Reduce-Only`, `Bracket TP/SL`, USD / Qty / %NAV / 1R sizing, pre-trade slippage & fat-finger preview).
  - Real Covariance / Euler Risk Contribution, Portfolio VaR & CVaR, Stress Testing, Cross-Market Correlation Heatmap, and Live Reconciliation Center.
  - Full Research OS integration: Cross-Sectional, Factor Lab, Two-Stage Backtest, HMM Regime, Multi-Pod Blueprint (HRP), Hypothesis Registry, Execution Alpha / TCA, Dual Paper Drift, and AI Dispatcher.
- **Multi-Monitor Tear-Off Workspaces & SSE Event Bus**:
  - Detachable acrylic sub-windows with saved multi-screen workspace presets and color-coded Symbol Linking.
  - Real-time backend SSE (`/api/stream/events`), configurable Local / Remote Cloud Executor profiles, and atomic `%LocalAppData%\PrismQuant\config\` storage.

## Build & Publish `.exe` Locally (Windows, .NET 10 SDK)
```powershell
cd desktop-win
dotnet publish PrismQuantDesktop\PrismQuantDesktop.csproj -c Release -r win-x64 --self-contained false -o publish
```
Output executable: `desktop-win\publish\PrismQuant.exe`

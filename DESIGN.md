---
version: alpha
name: PrismQuant Lumen OS
description: Local-first institutional quantitative research and execution workbench design system supporting dual dark/light liquid-glass themes, high-density tabular telemetry, and WCAG AA legibility.
colors:
  primary: "#0071E3"
  primary-dark: "#74B8FF"
  on-primary: "#FFFFFF"
  on-primary-dark: "#07172C"
  surface: "#FFFFFF"
  surface-subtle: "#F4F5F8"
  surface-dark: "#0F131D"
  surface-dark-elevated: "#171D2B"
  on-surface: "#1D1D1F"
  on-surface-muted: "#5B6370"
  on-surface-dark: "#EEF4FC"
  on-surface-dark-muted: "#8495B0"
  gain: "#15803D"
  gain-dark: "#34D399"
  loss: "#D92D20"
  loss-dark: "#FB7185"
  warn: "#9A5B00"
  warn-dark: "#FBBF24"
  teal: "#0F766E"
  teal-dark: "#2DD4BF"
typography:
  display:
    fontFamily: SF Pro Display
    fontSize: 28px
    fontWeight: 700
    lineHeight: 1.15
    letterSpacing: -0.02em
  heading-md:
    fontFamily: SF Pro Display
    fontSize: 16px
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: -0.01em
  body-md:
    fontFamily: SF Pro Text
    fontSize: 14px
    fontWeight: 400
    lineHeight: 1.5
  label-sm:
    fontFamily: SF Pro Text
    fontSize: 12px
    fontWeight: 600
    lineHeight: 1.2
  mono-data:
    fontFamily: JetBrains Mono
    fontSize: 13px
    fontWeight: 500
    lineHeight: 1.35
    fontFeature: '"tnum" 1'
rounded:
  sm: 10px
  md: 14px
  lg: 20px
  xl: 24px
  full: 999px
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 24px
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.label-sm}"
    rounded: "{rounded.full}"
    padding: "{spacing.md}"
    height: 36px
  button-primary-dark:
    backgroundColor: "{colors.primary-dark}"
    textColor: "{colors.on-primary-dark}"
    typography: "{typography.label-sm}"
    rounded: "{rounded.full}"
    padding: "{spacing.md}"
    height: 36px
  card-light:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.on-surface}"
    typography: "{typography.body-md}"
    rounded: "{rounded.lg}"
    padding: "{spacing.xl}"
  card-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.on-surface-dark}"
    typography: "{typography.body-md}"
    rounded: "{rounded.lg}"
    padding: "{spacing.xl}"
  panel-subtle-light:
    backgroundColor: "{colors.surface-subtle}"
    textColor: "{colors.on-surface-muted}"
    typography: "{typography.body-md}"
    rounded: "{rounded.md}"
    padding: "{spacing.lg}"
  panel-subtle-dark:
    backgroundColor: "{colors.surface-dark-elevated}"
    textColor: "{colors.on-surface-dark-muted}"
    typography: "{typography.body-md}"
    rounded: "{rounded.md}"
    padding: "{spacing.lg}"
  kpi-header:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.on-surface}"
    typography: "{typography.display}"
    rounded: "{rounded.xl}"
    padding: "{spacing.xl}"
  section-title:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.on-surface}"
    typography: "{typography.heading-md}"
    padding: "{spacing.sm}"
  metric-gain-light:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.gain}"
    typography: "{typography.mono-data}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
  metric-gain-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.gain-dark}"
    typography: "{typography.mono-data}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
  metric-loss-light:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.loss}"
    typography: "{typography.mono-data}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
  metric-loss-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.loss-dark}"
    typography: "{typography.mono-data}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
  metric-warn-light:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.warn}"
    typography: "{typography.label-sm}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
  metric-warn-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.warn-dark}"
    typography: "{typography.label-sm}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
  metric-teal-light:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.teal}"
    typography: "{typography.label-sm}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
  metric-teal-dark:
    backgroundColor: "{colors.surface-dark}"
    textColor: "{colors.teal-dark}"
    typography: "{typography.label-sm}"
    rounded: "{rounded.sm}"
    padding: "{spacing.xs}"
---

# PrismQuant · Lumen OS 1.5 Design System

## Overview

**Lumen OS 1.5** (`v0.33.0`) is the local-first quantitative research and multi-venue execution surface of **PrismQuant**. Its visual language combines institutional precision with calm, frosted-surface legibility across two first-class themes (Deep Obsidian Dark and Daylight Mist Light) and two zero-reload UI design styles (**Android 16 Material You M3 Expressive** by default, switchable to **Classic Aurora Glass**).

- **Tone**: Analytical, calm, verifiable, and dense without clutter. Every pixel prioritizes live prices, risk boundaries, kill-switch readiness, and falsification evidence over decorative marketing chrome.
- **Immediacy**: As an operational terminal, Lumen OS 1.5 opens directly into live telemetry, market canvases, and execution controls rather than a marketing hero banner.

## Colors

All semantic foreground/background pairs across both themes meet **WCAG 2.1 AA (>= 4.5:1)** minimum contrast, verified via `designmd lint DESIGN.md`.

- **Primary (`#0071E3` light / `#74B8FF` dark)**: Reserved for primary interactive affordances, active navigation tabs, and high-visibility `:focus-visible` keyboard focus rings.
- **Surfaces (`#FFFFFF` / `#F4F5F8` light; `#0F131D` / `#171D2B` dark)**: Translucent frosted cards backed by subtle ambient aurora mesh gradients, preserving figure-ground separation without washing out tabular numbers.
- **Semantic Market States**:
  - **Gain (`#15803D` light / `#34D399` dark)**: Positive PnL, long/buy affordances, and passing readiness gates.
  - **Loss (`#D92D20` light / `#FB7185` dark)**: Drawdown, short/sell affordances, and global `KILL_SWITCH` alerts.
  - **Warn (`#9A5B00` light / `#FBBF24` dark)**: Caution states, paper-soak reminders, and degraded telemetry (darkened in light mode from `#C27803` to exceed 4.5:1 AA contrast).
  - **Teal (`#0F766E` light / `#2DD4BF` dark)**: Microstructure telemetry, liquidity indicators, and secondary accents (darkened in light mode from `#0D9488` to exceed 4.5:1 AA contrast).
- **Color Scheme Sync**: Both `html[data-theme]` and `<meta name="color-scheme">` stay synchronized on initial paint (preventing FOUC) and across browser tabs via `storage` events.

## Typography

Lumen OS enforces a disciplined **two-family system** (UI Sans + Technical Mono):

- **UI Sans (`SF Pro Display` / `SF Pro Text` / `Segoe UI Variable` / `PingFang SC`)**: Used for navigation, headings (`text-wrap: balance`), body prose (`text-wrap: pretty`), and controls.
- **Technical Mono (`JetBrains Mono` / `SFMono-Regular` / `Consolas`)**: Used strictly for code identifiers, order hashes, symbols, and aligned numeric telemetry with `font-variant-numeric: tabular-nums` (`tnum`) so rapidly ticking order books and equity curves never jitter horizontally.

## Layout

- **Fluid Single-Line Topbar**: A compact floating navigation island keeps domain switching, market clock, theme/locale controls, notifications, settings, and the global `KILL` switch aligned on one horizontal axis.
- **Spacing Rhythm**: Built on a 4px micro-step / 8px base rhythm (`4px`, `8px`, `12px`, `16px`, `24px`), with `scrollbar-gutter: stable` on the root scroll container to eliminate horizontal layout shifts when switching views or opening modals.
- **Rendering Isolation**: Heavy below-the-fold scroll containers, tables, and inactive drawer panes apply `content-visibility: auto` paired with explicit `contain-intrinsic-size` (with `contain: layout style paint` fallback) to keep Interaction to Next Paint (INP) fast during high-frequency WebSocket ticks.
- **Responsive Tables**: Scrollable data grids declare `container-type: inline-size` with sticky headers so dense tables remain navigable across desktop and narrow viewports.

## Elevation & Depth

- **Translucent Tonal Hierarchy**: Cards sit on crisp 1px borders (`--border`) with calibrated glass blur and subtle directional shadows rather than heavy drop shadows.
- **Modal & Drawer Containment**: All modal backdrops (`overflow: hidden`) and overlay scroll containers (settings drawer, notification popover, live-arm safety modals) enforce `overscroll-behavior: contain` so wheel and touch gestures never bleed through to the underlying terminal.
- **Forced Colors Mode**: Under Windows High Contrast (`@media (forced-colors: active)`), shadows and gradients gracefully yield to explicit `CanvasText` / `Highlight` borders and outlines.

## Shapes

- **Consistent Concentric Radii**: Small chips and badges use `10px`, inputs and sub-panels use `14px`, primary cards use `20px`, major modal shells use `24px`, and pill toggles/CTAs use `999px`.

## Components

- **Primary Buttons & M3 Expressive Motion**: High-contrast pill buttons (`button-primary` / `button-primary-dark`) with minimum 36px height and explicit property transitions (`background-color`, `border-color`, `color`, `transform`, `box-shadow` at `150ms–200ms cubic-bezier(0.22, 1, 0.36, 1)`), complemented by damped-spring physics on the Research OS LLM Dispatcher drawer.
- **Liquid-Glass Market Surfaces**: TradingView Lightweight Charts liquid-glass K-line stage (`kline_chart.js` / `GET /api/terminal/klines`), custom 22px liquid-glass Research OS date picker, and frosted-glass `0% -> 100%` 6-gate AST audit modal with read-only source inspector for custom `.py` strategy plugins.
- **Cards & Sub-Panels**: Single-level surface separation without deeply nested bordered card-in-card cages (including the `3x2` full-symmetry 6-Layer Risk Command Center).
- **Accessible Controls**: All interactive controls expose consistent `:focus-visible` outlines (`2px solid` with `2px` offset) and keyboard reachability including a top skip-to-main-content link.
- **Live Safety Gates**: Destructive and live-trading actions (`KILL`, Live Unlock, Order Confirmation, `>= 5x` fixed-leverage risk modal within the global `<= 30x` leverage ceiling) use explicit multi-step confirmations and never rely on color alone to convey state.

## Do's and Don'ts

- **Do** validate every color or typography update with `designmd lint DESIGN.md` and keep WCAG AA contrast >= 4.5:1 on both dark and light surfaces.
- **Do** name explicit CSS transition properties (`background-color`, `border-color`, `color`, `transform`, `opacity`) and honor `@media (prefers-reduced-motion: reduce)`.
- **Do** use `element.replaceChildren()` for clearing DOM containers and ES2023 non-mutating array methods (`.toSorted()`, `.toReversed()`, `.findLast()`).
- **Don't** use `transition: all`, unguarded `innerHTML = ''`, or apply `content-visibility: auto` to above-the-fold hero/topbar elements.
- **Don't** convey risk or order status by color alone; always pair semantic colors with clear text labels or icons.

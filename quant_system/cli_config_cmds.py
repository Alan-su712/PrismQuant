"""PrismQuant CLI 开发者操作台：策略调参、渠道/模型配置、加密金库、进程控制、急停恢复与新手向导 Mixin。"""

from __future__ import annotations

import getpass
import json
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

import quant_system.engine.paper_validation as _paper_val
import quant_system.engine.runner as _runner
import quant_system.llm.provider_gateway as _llm_gw
import quant_system.runtime_config as _rt_cfg
import quant_system.venues.factory as _venue_factory
from quant_system.cli_i18n import (
    llm_label,
    localize_llm_guide,
    localize_venue_guide,
    param_label,
    strategy_label,
    venue_label,
)
from quant_system.onboarding_guides import (
    LLM_ONBOARDING_GUIDES,
    VENUE_ONBOARDING_GUIDES,
    get_llm_guide,
    get_venue_guide,
)
from quant_system.paths import H19_WATCHLIST_PATH, KILL_SWITCH_PATH
from quant_system.runtime_config import (
    DEFAULT_CRYPTO_UNIVERSE,
    DEVELOPER_PARAM_SPECS,
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
)
from quant_system.secrets_store import SecretStoreError, get_secret_masked
from quant_system.settings_service import (
    VERSION_DISPLAY,
    _allowed_secret_keys,
    _is_port_listening,
    _parse_typed_param,
    apply_settings_update,
    build_settings_snapshot,
    build_strategy_catalog,
    downgrade_to_paper_atomic,
)
from quant_system.strategy.alpha_stock_swing import ALPHA_STOCK_UNIVERSE
from quant_system.strategy.registry import AUDIT_REGISTRY, STRATEGY_REGISTRY, strategy_choices
from quant_system.symbol_names import cn_name


class ConfigAndControlCommandsMixin:
    """策略切换、开发者调参、标的池、渠道/模型网关、DPAPI 金库、后台服务、双因子急停恢复与新手向导指令。"""

    def _cmd_strategy(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        catalog = build_strategy_catalog()

        if sub == "list":
            if as_json:
                self.out(json.dumps({"active": cfg.strategy_mode, "strategies": catalog}, ensure_ascii=False, indent=2))
                return 0
            rows = [
                [
                    ("*" if s["name"] == cfg.strategy_mode else " ") + s["name"],
                    s["research_id"],
                    self._t("Paper Only", "仅模拟盘") if s["paper_only"] else self._t("Live Eligible", "允许实盘"),
                    str(s["max_positions"]),
                    f"{s['intraday_stop_loss_pct']*100:.1f}%",
                    str(s["universe_size"]),
                    strategy_label(s["name"], s["label_cn"], self.lang)[:46],
                ]
                for s in catalog
            ]
            self.out_table(
                self._t("PrismQuant Strategy Registry (11 Strategies)", "PrismQuant 策略注册库 (11 套策略)"),
                [self._t("Strategy ID", "策略 ID"), self._t("Ref", "研究编号"), self._t("Gate", "门禁"), self._t("Slots", "槽位"), self._t("Stop", "止损"), self._t("Size", "标的数"), self._t("Description", "说明")],
                rows,
            )
            return 0

        if sub == "info" and len(args) >= 2:
            name = args[1].strip()
            spec = STRATEGY_REGISTRY.get(name)
            if spec is None:
                self.out(self._t(f"Strategy `{name}` not found. Run `strategy list`.", f"未找到策略 `{name}`，输入 `strategy list` 查看全部策略。"), style="yellow")
                return 1
            info = next(s for s in catalog if s["name"] == name)
            if as_json:
                self.out(json.dumps(info, ensure_ascii=False, indent=2))
                return 0
            self.out_panel(
                self._t(f"Strategy Detail · {spec.name}", f"策略详情 · {spec.name}"),
                [
                    f"{self._t('Description', '名称描述')} : {strategy_label(spec.name, spec.label_cn, self.lang)}",
                    f"{self._t('Research ID', '研究编号')} : {spec.research_id} · {self._t('Live Gate', '实盘门禁')}={self._t('paper_only', '仅模拟盘 (paper_only)') if spec.paper_only else self._t('live_eligible (90d validation)', '允许实盘 (需通过90天验收)')}",
                    f"{self._t('Defaults', '默认参数')}    : max_positions={spec.max_positions} · max_position_pct={spec.max_position_pct:.0%} · stop_loss={spec.intraday_stop_loss_pct:.1%} · history_days={spec.history_days}",
                    f"{self._t('Universe', '默认标的')}    : {', '.join(spec.universe)}",
                ],
            )
            return 0

        if sub == "use" and len(args) >= 2:
            name = args[1].strip()
            if name not in STRATEGY_REGISTRY:
                self.out(self._t(f"Unknown strategy `{name}`. Available: {', '.join(strategy_choices())}", f"未知策略 `{name}`，可选：{', '.join(strategy_choices())}"), style="yellow")
                return 1
            apply_settings_update({"config": {"strategy_mode": name}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ Default strategy switched to `{name}` (takes effect on next engine start).",
                    f"✓ 默认策略已切换为 `{name}`（重启模拟盘进程即刻生效）。",
                ),
                style="green",
            )
            return 0

        self.out(self._t("Usage: `strategy list` | `strategy info <name>` | `strategy use <name>`", "用法：`strategy list` | `strategy info <name>` | `strategy use <name>`"))
        return 1

    def _cmd_params(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "show"
        cfg = _rt_cfg.load_runtime_config(self.config_path)

        if sub in {"show", "diff"}:
            group_filter = args[1].lower() if (sub == "show" and len(args) >= 2) else ""
            entries: list[dict[str, Any]] = []
            for key, spec in DEVELOPER_PARAM_SPECS.items():
                if group_filter and spec["group"] != group_filter:
                    continue
                if spec["group"] == "llm":
                    cur_val = getattr(cfg, key)
                    overridden = cur_val != spec["default"]
                elif spec["group"] == "strategy":
                    overridden = key in cfg.strategy_overrides
                    cur_val = cfg.strategy_overrides.get(key, spec["default"])
                else:
                    overridden = key in cfg.risk_overrides
                    cur_val = cfg.risk_overrides.get(key, spec["default"])
                if sub == "diff" and not overridden:
                    continue
                if spec["type"] == "choice":
                    bounds_str = "/".join(str(c) for c in spec.get("choices", ()))
                elif spec["type"] == "bool":
                    bounds_str = "true/false"
                elif "min" in spec and "max" in spec:
                    bounds_str = f"[{spec['min']}, {spec['max']}]"
                else:
                    bounds_str = "-"
                entries.append({
                    "key": key,
                    "group": spec["group"],
                    "value": cur_val,
                    "default": spec["default"],
                    "overridden": overridden,
                    "bounds": bounds_str,
                    "label": param_label(key, spec["label"], self.lang),
                })
            if as_json:
                self.out(json.dumps(entries, ensure_ascii=False, indent=2))
                return 0
            if sub == "diff" and not entries:
                self.out(self._t("All developer parameters are currently at factory defaults (0 overrides).", "当前所有开发者参数均为出厂默认值（0 项覆盖）。"), style="bright_black")
                return 0
            rows = [
                [
                    ("*" if e["overridden"] else " ") + e["key"],
                    e["group"],
                    str(e["value"]),
                    str(e["default"]),
                    e["bounds"],
                    e["label"],
                ]
                for e in entries
            ]
            tbl_title = (
                self._t("Overridden Developer Parameters (diff vs factory defaults)", "已覆盖开发者参数差异 (对比出厂默认)")
                if sub == "diff"
                else self._t("Developer Tunable Parameter Matrix (* = overridden; live hard gates locked)", "开发者可调参数矩阵 (* 表示已覆盖默认；实盘硬红线不可突破)")
            )
            self.out_table(
                tbl_title,
                [self._t("Param Key", "参数键"), self._t("Group", "分组"), self._t("Current", "当前值"), self._t("Default", "默认"), self._t("Bounds", "安全范围"), self._t("Description", "说明")],
                rows,
            )
            return 0

        if sub == "set" and len(args) >= 3:
            key = args[1].strip()
            raw_val = args[2].strip()
            ok, parsed, err = _parse_typed_param(key, raw_val)
            if not ok:
                self.out(self._t(f"Validation failed: {err}", f"参数校验失败：{err}"), style="red")
                return 1
            spec = DEVELOPER_PARAM_SPECS[key]
            if spec["group"] == "llm":
                patch = {"config": {key: parsed}}
            elif spec["group"] == "strategy":
                patch = {"config": {"strategy_overrides": {key: parsed}}}
            else:
                patch = {"config": {"risk_overrides": {key: parsed}}}
            apply_settings_update(patch, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(self._t(f"✓ Set `{key} = {parsed}` (persisted).", f"✓ 已设置 `{key} = {parsed}`（已持久化，重启引擎或下轮读取生效）。"), style="green")
            return 0

        if sub == "reset":
            if len(args) >= 2:
                key = args[1].strip()
                spec = DEVELOPER_PARAM_SPECS.get(key)
                if spec is None:
                    self.out(self._t(f"Unknown parameter `{key}`.", f"未知参数 `{key}`。"), style="yellow")
                    return 1
                if spec["group"] == "llm":
                    patch = {"config": {key: spec["default"]}}
                elif spec["group"] == "strategy":
                    patch = {"config": {"strategy_overrides": {key: ""}}}
                else:
                    patch = {"config": {"risk_overrides": {key: ""}}}
                apply_settings_update(patch, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(self._t(f"✓ Reset `{key}` to factory default `{spec['default']}`.", f"✓ 参数 `{key}` 已恢复默认值 `{spec['default']}`。"), style="green")
                return 0
            apply_settings_update({"reset_overrides": True}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(self._t("✓ All developer overrides & custom universe reset to factory defaults.", "✓ 全部开发者覆盖参数与自定义标的池已恢复出厂默认。"), style="green")
            return 0

        self.out(self._t("Usage: `params show [llm|strategy|risk]` | `params diff` | `params set <key> <val>` | `params reset [key]`", "用法：`params show [llm|strategy|risk]` | `params diff` | `params set <key> <val>` | `params reset [key]`"))
        return 1

    def _cmd_universe(self, args: list[str], as_json: bool) -> int:
        from quant_system.strategy.dynamic_universe import resolve_active_dynamic_universe

        cfg = _rt_cfg.load_runtime_config(self.config_path)
        is_crypto = cfg.market_track == "crypto_spot"
        sub = args[0].lower() if args else "list"
        h19_p = self._explicit_h19_path or H19_WATCHLIST_PATH
        dyn_enabled = bool(getattr(cfg, "dynamic_universe_enabled", True))

        if sub == "dynamic":
            action = args[1].lower() if len(args) >= 2 else "status"
            if action in {"on", "off"}:
                turn_on = action == "on"
                snap = apply_settings_update({"config": {"dynamic_universe_enabled": turn_on}}, config_path=self.config_path, secrets_path=self.secrets_path)
                dyn_info = resolve_active_dynamic_universe(h19_watchlist_path=h19_p)
                if as_json:
                    self.out(json.dumps({"ok": True, "dynamic_universe_enabled": turn_on, "dynamic": dyn_info, "config": snap["config"]}, ensure_ascii=False, indent=2))
                    return 0
                st_s = self._t("ENABLED (Zero-Hindsight Rolling Top-20)", "已开启（无后视镜月度滚动 Top-20）") if turn_on else self._t("DISABLED (Fixed 20-Stock Pool)", "已关闭（回退固定 20 股池）")
                self.out(f"✓ Dynamic Universe -> {st_s}", style="green" if turn_on else "yellow")
                return 0
            dyn_info = resolve_active_dynamic_universe(h19_watchlist_path=h19_p, force_refresh=(action == "refresh"))
            if as_json:
                self.out(json.dumps({"enabled": dyn_enabled, **dyn_info}, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Status / Month', '开关状态/月份')}: {'ON' if dyn_enabled else 'OFF'} · {dyn_info.get('month_key')} ({dyn_info.get('source')})",
                f"{self._t('Selection Rule', '因果选池公式')}: {dyn_info.get('selection_rule')}",
                f"{self._t('Active Top-20', '当月滚动 Top-20')}: {', '.join(dyn_info.get('selected_symbols') or [])}",
            ]
            self.out_panel(self._t("Zero-Hindsight Monthly Dynamic Rolling Universe", "无后视镜月度动态滚动选池状态"), lines)
            return 0

        if is_crypto:
            cur_list = list(cfg.crypto_universe)
            pool_tag = cfg.market_track
        elif cfg.us_custom_universe:
            cur_list = list(cfg.us_custom_universe)
            pool_tag = "us_custom"
        elif dyn_enabled and cfg.strategy_mode == "alpha_stock_swing":
            dyn_info = resolve_active_dynamic_universe(h19_watchlist_path=h19_p)
            cur_list = list(dyn_info.get("selected_symbols") or ALPHA_STOCK_UNIVERSE)
            pool_tag = f"dynamic_rolling/{dyn_info.get('month_key', '')}"
        else:
            cur_list = list(ALPHA_STOCK_UNIVERSE)
            pool_tag = cfg.market_track

        if sub == "list":
            if as_json:
                self.out(json.dumps({"track": cfg.market_track, "pool_mode": pool_tag, "dynamic_universe_enabled": dyn_enabled, "symbols": cur_list}, ensure_ascii=False, indent=2))
                return 0
            rows = [[str(i), sym] if self.lang == "en" else [sym, cn_name(sym) or "-"] for i, sym in enumerate(cur_list, 1)]
            cols = ["#", "Symbol"] if self.lang == "en" else [self._t("Symbol", "代码"), self._t("Name", "中文名")]
            self.out_table(self._t(f"Active Track Universe ({pool_tag}, n={len(rows)})", f"当前激活轨道标的池 ({pool_tag}, 共 {len(rows)} 只)"), cols, rows)
            return 0

        if sub in {"add", "rm", "remove"} and len(args) >= 2:
            targets = [s.strip().upper().replace("/", "") for s in args[1:] if s.strip()]
            new_list = list(cur_list)
            if sub == "add":
                for t in targets:
                    if t not in new_list:
                        new_list.append(t)
            else:
                new_list = [s for s in new_list if s not in set(targets)]
            field_name = "crypto_universe" if is_crypto else "us_custom_universe"
            apply_settings_update({"config": {field_name: new_list}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ Updated {field_name} ({len(new_list)} symbols): {', '.join(new_list[:10])}{'...' if len(new_list) > 10 else ''}",
                    f"✓ 已更新 {field_name}（共 {len(new_list)} 只）：{', '.join(new_list[:10])}{'...' if len(new_list) > 10 else ''}",
                ),
                style="green",
            )
            return 0

        if sub == "reset":
            patch = {"crypto_universe": list(DEFAULT_CRYPTO_UNIVERSE)} if is_crypto else {"us_custom_universe": []}
            apply_settings_update({"config": patch}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(self._t("✓ Universe restored to strategy defaults.", "✓ 标的池已恢复默认配置。"), style="green")
            return 0

        self.out(self._t("Usage: `universe list` | `universe dynamic on|off|status|refresh` | `universe add <SYM...>` | `universe rm <SYM...>` | `universe reset`", "用法：`universe list` | `universe dynamic on|off|status|refresh` | `universe add <SYM...>` | `universe rm <SYM...>` | `universe reset`"))
        return 1

    def _cmd_venue(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        snap = build_settings_snapshot(config_path=self.config_path, secrets_path=self.secrets_path)
        cfg = snap["config"]

        if sub == "list":
            if as_json:
                self.out(json.dumps({"active": cfg["venue"], "venues": snap["venue_presets"]}, ensure_ascii=False, indent=2))
                return 0
            rows = []
            for vid, vm in snap["venue_presets"].items():
                mark = "*" if vid == cfg["venue"] else " "
                st = (
                    self._t("Configured", "已配凭据")
                    if vm["credentials_configured"]
                    else (self._t("Zero-Key Quotes", "免密公开行情") if vm["supports_public_quotes_without_key"] else self._t("Setup Needed", "待配置"))
                )
                rows.append([mark + vid, vm["market_track"], st, venue_label(vid, vm["label"], self.lang)])
            self.out_table(
                self._t("5 Brokerage & 24/7 Spot Crypto Venues", "五大证券与加密现货渠道"),
                [self._t("Venue ID", "渠道 ID"), self._t("Track", "轨道"), self._t("Status", "状态"), self._t("Name", "名称")],
                rows,
            )
            return 0

        if sub == "use" and len(args) >= 2:
            vid = args[1].strip().lower()
            if vid not in VENUE_PRESETS:
                self.out(self._t(f"Unknown venue `{vid}`. Options: {', '.join(VENUE_PRESETS)}", f"未知渠道 `{vid}`，可选：{', '.join(VENUE_PRESETS)}"), style="yellow")
                return 1
            apply_settings_update({"config": {"venue": vid}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ Active venue switched to `{vid}` ({venue_label(vid, VENUE_PRESETS[vid]['label'], self.lang)}). Run `guide {vid}` for setup steps.",
                    f"✓ 活跃渠道已切换为 `{vid}` ({venue_label(vid, VENUE_PRESETS[vid]['label'], self.lang)})。输入 `guide {vid}` 查看接入教程。",
                ),
                style="green",
            )
            return 0

        if sub == "test":
            vid = args[1].strip().lower() if len(args) >= 2 else cfg["venue"]
            cur_cfg = _rt_cfg.load_runtime_config(self.config_path)
            res = _venue_factory.test_venue_connection(vid, cur_cfg, secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            tag = self._t("PASS", "通过") if res.get("ok") else self._t("FAIL", "失败")
            self.out(f"[{tag}] {vid.upper()}: {res.get('message')}", style="green" if res.get("ok") else "red")
            return 0 if res.get("ok") else 1

        if sub == "guide":
            vid = args[1].strip().lower() if len(args) >= 2 else cfg["venue"]
            return self._cmd_guide([vid], as_json)

        self.out(self._t("Usage: `venue list` | `venue use <schwab|ibkr|binance|bybit|okx>` | `venue test [id]` | `venue guide [id]`", "用法：`venue list` | `venue use <schwab|ibkr|binance|bybit|okx>` | `venue test [id]` | `venue guide [id]`"))
        return 1

    def _cmd_llm(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        snap = build_settings_snapshot(config_path=self.config_path, secrets_path=self.secrets_path)
        cfg = snap["config"]

        if sub == "list":
            if as_json:
                self.out(json.dumps({"active": cfg["llm_provider"], "providers": snap["llm_presets"]}, ensure_ascii=False, indent=2))
                return 0
            rows = []
            for pid, pm in snap["llm_presets"].items():
                mark = "*" if pid == cfg["llm_provider"] else " "
                ks = pm.get("key_status") or {}
                if not pm.get("requires_key", True):
                    st = self._t("No Key ($0)", "免密钥 ($0)")
                else:
                    st = ks.get("masked") or self._t("Missing", "未配置")
                rows.append([mark + pid, pm["default_model"] or self._t("Custom", "自定义"), st, llm_label(pid, pm["label"], self.lang)])
            self.out_table(
                self._t("8 AI Model Gateway Presets (2026-11 Official Models)", "八大 AI 模型网关预设（2026-11 官方模型）"),
                [self._t("Provider", "厂商 ID"), self._t("Default Model", "默认模型"), self._t("Key Status", "密钥状态"), self._t("Name", "名称")],
                rows,
            )
            return 0

        if sub == "use" and len(args) >= 2:
            pid = args[1].strip().lower()
            if pid not in LLM_PROVIDER_PRESETS:
                self.out(self._t(f"Unknown provider `{pid}`. Options: {', '.join(LLM_PROVIDER_PRESETS)}", f"未知厂商 `{pid}`，可选：{', '.join(LLM_PROVIDER_PRESETS)}"), style="yellow")
                return 1
            apply_settings_update({"config": {"llm_provider": pid}}, config_path=self.config_path, secrets_path=self.secrets_path)
            rec = LLM_PROVIDER_PRESETS[pid].get("recommended_models") or []
            rec_hint = f" · 2026: {', '.join(rec[:3])}" if rec else ""
            self.out(
                self._t(
                    f"✓ AI gateway switched to `{pid}`{rec_hint}. Run `guide {pid}` or `llm model` to pick a model.",
                    f"✓ AI 模型网关已切换为 `{pid}`{rec_hint}。输入 `guide {pid}` 看教程或 `llm model` 选模型。",
                ),
                style="green",
            )
            return 0

        if sub in {"model", "models"}:
            if len(args) >= 2:
                new_m = args[1].strip()
                apply_settings_update({"config": {"llm_model": new_m}}, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(self._t(f"✓ Model ID updated to `{new_m}`.", f"✓ 模型 ID 已更新为 `{new_m}`。"), style="green")
                return 0
            pid = cfg["llm_provider"]
            pm = snap["llm_presets"].get(pid, {})
            recs = list(pm.get("recommended_models") or [])
            cur_m = cfg["llm_model"] or pm.get("default_model") or ""
            if as_json:
                self.out(json.dumps({"provider": pid, "active_model": cur_m, "recommended_models": recs}, ensure_ascii=False, indent=2))
                return 0
            rows = [[("*" if m == cur_m else " ") + m, self._t("Active", "当前生效") if m == cur_m else self._t("2026 Recommended", "2026 官方推荐")] for m in recs]
            self.out_table(
                self._t(f"Recommended 2026 Models · {pid.upper()} (run `llm model <id>` or Tab)", f"2026 官方推荐模型 · {pid.upper()}（输入 `llm model <id>` 或按 Tab 补全）"),
                [self._t("Model ID", "模型 ID"), self._t("Status", "状态")],
                rows,
            )
            return 0

        if sub == "temp" and len(args) >= 2:
            return self._cmd_params(["set", "llm_temperature", args[1]], as_json)

        if sub in {"on", "off"}:
            apply_settings_update({"config": {"llm_enabled": sub == "on"}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ AI risk-light filter {'ENABLED' if sub == 'on' else 'DISABLED (pure quant rules, $0 token spend)'}.",
                    f"✓ AI 风险灯已{'启用' if sub == 'on' else '关闭（纯量化规则零费用运行）'}。",
                ),
                style="green",
            )
            return 0

        if sub == "test":
            cur_cfg = _rt_cfg.load_runtime_config(self.config_path)
            res = _llm_gw.test_llm_connection(cur_cfg, secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            tag = self._t("PASS", "通过") if res.get("ok") else self._t("FAIL", "失败")
            self.out(f"[{tag}] {res.get('message')}", style="green" if res.get("ok") else "red")
            return 0 if res.get("ok") else 1

        if sub == "guide":
            pid = args[1].strip().lower() if len(args) >= 2 else cfg["llm_provider"]
            return self._cmd_guide([pid], as_json)

        self.out(self._t("Usage: `llm list|use <id>|model [id]|temp <0-1>|on|off|test|guide [id]`", "用法：`llm list|use <id>|model [id]|temp <0-1>|on|off|test|guide [id]`"))
        return 1

    def _cmd_secret(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        allowed = sorted(_allowed_secret_keys())

        if sub == "list":
            items = [
                {"key": k, **get_secret_masked(k, path=self.secrets_path)}
                for k in allowed
            ]
            if as_json:
                self.out(json.dumps(items, ensure_ascii=False, indent=2))
                return 0
            rows = [
                [it["key"], self._t("Encrypted", "已加密") if it["configured"] else self._t("Empty", "未配置"), it["masked"] or "-", it["source"] or "-"]
                for it in items
            ]
            self.out_table(
                self._t("Windows DPAPI Local Encrypted Vault (Never Echoes Plaintext)", "Windows DPAPI 本机加密密钥库（永不输出明文）"),
                [self._t("Secret Key", "密钥键名"), self._t("Status", "状态"), self._t("Masked", "脱敏掩码"), self._t("Source", "来源")],
                rows,
            )
            return 0

        if sub == "set" and len(args) >= 2:
            key = args[1].strip()
            if key not in allowed:
                self.out(self._t(f"Secret key `{key}` is not allowed. Run `secret list` for valid keys.", f"不允许的密钥键名 `{key}`，输入 `secret list` 查看白名单。"), style="red")
                return 1
            if len(args) >= 3:
                val = args[2].strip()
            else:
                prompt_txt = self._t(f"Enter {key} (encrypted via Windows DPAPI): ", f"请输入 {key}（将加密存入本机 DPAPI）：")
                val = (
                    self.input_fn(prompt_txt).strip()
                    if self._custom_io
                    else getpass.getpass(prompt_txt).strip()
                )
            if not val:
                self.out(self._t("Empty input; unchanged.", "输入为空，未修改。"), style="yellow")
                return 1
            try:
                apply_settings_update({"secrets": {key: val}}, config_path=self.config_path, secrets_path=self.secrets_path)
            except SecretStoreError as err:
                self.out(self._t(f"✗ Vault sealed/locked: {err}", f"✗ 安全金库处于封存态，拒绝修改：{err}"), style="red")
                return 2
            st = get_secret_masked(key, path=self.secrets_path)
            self.out(self._t(f"✓ Secret `{key}` saved encrypted (masked: {st['masked']}).", f"✓ 密钥 `{key}` 已加密落盘（掩码：{st['masked']}）。"), style="green")
            return 0

        if sub in {"del", "rm", "delete"} and len(args) >= 2:
            key = args[1].strip()
            if key not in allowed:
                self.out(self._t(f"Unknown secret key `{key}`.", f"未知密钥键名 `{key}`。"), style="yellow")
                return 1
            try:
                apply_settings_update({"clear_secrets": [key]}, config_path=self.config_path, secrets_path=self.secrets_path)
            except SecretStoreError as err:
                self.out(self._t(f"✗ Vault sealed/locked: {err}", f"✗ 安全金库处于封存态，拒绝删除：{err}"), style="red")
                return 2
            self.out(self._t(f"✓ Removed `{key}` from local DPAPI vault.", f"✓ 已从本机 DPAPI 密钥库移除 `{key}`。"), style="green")
            return 0

        self.out(self._t("Usage: `secret list` | `secret set <key>` | `secret del <key>`", "用法：`secret list` | `secret set <key>` | `secret del <key>`"))
        return 1

    def _cmd_guide(self, args: list[str], as_json: bool) -> int:
        target = args[0].strip().lower() if args else _rt_cfg.load_runtime_config(self.config_path).venue
        if target in VENUE_ONBOARDING_GUIDES:
            g = localize_venue_guide(target, get_venue_guide(target), self.lang)
            if as_json:
                self.out(json.dumps(g, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Portal', '官方入口')}  : {g['portal_label']}  ({g['portal_url']})",
                f"{self._t('Summary', '说明')}     : {g['summary']}",
                "",
                self._t("[Setup Steps]", "【操作步骤】"),
                *[f"  {i}. {step}" for i, step in enumerate(g["steps"], 1)],
                "",
                self._t("[Required Permissions]", "【建议勾选权限】"),
                *[f"  + {p}" for p in g["permissions_allow"]],
                "",
                self._t("[Strictly Forbidden]", "【严禁勾选权限】"),
                *[f"  ! {p}" for p in g["permissions_deny"]],
                "",
                f"{self._t('Note', '注意事项')}: {g['tips']}",
            ]
            self.out_panel(g["title"], lines, border="#3b82f6")
            return 0

        if target in LLM_ONBOARDING_GUIDES:
            g = localize_llm_guide(target, get_llm_guide(target), self.lang)
            if as_json:
                self.out(json.dumps(g, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Portal', '官方入口')}   : {g['portal_label']}  ({g['portal_url'] or self._t('Custom URL', '自定义地址')})",
                f"{self._t('Pricing', '费率参考')}  : {g['cost_hint']}",
                "",
                self._t("[Setup Steps]", "【配置步骤】"),
                *[f"  {i}. {step}" for i, step in enumerate(g["steps"], 1)],
            ]
            self.out_panel(self._t(f"AI Gateway Setup Guide · {target.upper()}", f"AI 模型接入教程 · {target.upper()}"), lines, border="#06b6d4")
            return 0

        self.out(
            self._t(
                f"No guide found for `{target}`. Venues: {', '.join(VENUE_ONBOARDING_GUIDES)} | LLMs: {', '.join(LLM_ONBOARDING_GUIDES)}",
                f"未找到 `{target}` 的引导教程。可选渠道：{', '.join(VENUE_ONBOARDING_GUIDES)}；可选模型：{', '.join(LLM_ONBOARDING_GUIDES)}",
            )
        )
        return 1

    def _cmd_start(self, args: list[str], _as_json: bool) -> int:
        if not args:
            self.out(self._t("Usage: `start paper [--venue V] [--strategy S]` or `start dashboard [--port 8770]`", "用法：`start paper [--venue V] [--strategy S]` 或 `start dashboard [--port 8770]`"))
            return 1
        target = args[0].lower()
        if target not in {"paper", "dashboard"}:
            self.out(
                self._t(
                    "Only `paper` or `dashboard` can be launched in background here; `live` requires dedicated interactive confirmation.",
                    "仅支持在操作台托管启动 `paper`（模拟盘）或 `dashboard`（本机看板）；实盘必须经独立交互终端人工确认。",
                ),
                style="yellow",
            )
            return 1
        old = self._managed_procs.get(target)
        if old is not None and old.poll() is None:
            self.out(self._t(f"`{target}` is already running (PID {old.pid}).", f"{target} 已在运行中（PID {old.pid}），无需重复启动。"), style="yellow")
            return 0
        cmd = [sys.executable, "-m", "prismquant", target, *args[1:]]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._managed_procs[target] = proc
        self.out(
            self._t(
                f"✓ Launched `{target}` in background (PID {proc.pid}). Use `ps` to inspect, `stop {target}` to stop.",
                f"✓ 已在后台拉起 `{target}`（PID {proc.pid}）。使用 `ps` 查看状态，`stop {target}` 停止。",
            ),
            style="green",
        )
        return 0

    def _cmd_stop(self, args: list[str], _as_json: bool) -> int:
        target = args[0].lower() if args else "all"
        names = list(self._managed_procs.keys()) if target == "all" else [target]
        stopped = []
        for name in names:
            proc = self._managed_procs.get(name)
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                stopped.append(f"{name}(PID {proc.pid})")
            self._managed_procs.pop(name, None)
        if stopped:
            self.out(self._t(f"✓ Stopped managed processes: {', '.join(stopped)}", f"✓ 已停止托管进程：{', '.join(stopped)}"), style="green")
        else:
            self.out(self._t("No running managed processes to stop.", "当前没有需要停止的托管进程。"), style="bright_black")
        return 0

    def _cmd_ps(self, _args: list[str], as_json: bool) -> int:
        items = [
            {"name": n, "pid": p.pid, "status": "RUNNING" if p.poll() is None else f"EXITED({p.returncode})"}
            for n, p in self._managed_procs.items()
        ]
        if as_json:
            self.out(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        rows = [[it["name"], str(it["pid"]), it["status"]] for it in items]
        self.out_table(self._t("Managed Background Processes", "操作台托管后台进程"), [self._t("Service", "服务名"), "PID", self._t("Status", "运行状态")], rows)
        return 0

    def _cmd_open(self, args: list[str], _as_json: bool) -> int:
        port = 8770
        if args and args[0].isdigit():
            port = max(1024, min(65535, int(args[0])))
        url = f"http://127.0.0.1:{port}/"
        if not _is_port_listening("127.0.0.1", port):
            self.out(
                self._t(
                    f"Dashboard port {port} is not listening yet. Run `start dashboard` first, then `open`.",
                    f"看板端口 {port} 尚未监听。请先输入 `start dashboard` 启动看板后再执行 `open`。",
                ),
                style="yellow",
            )
            return 1
        if not self._custom_io:
            webbrowser.open(url)
        self.out(self._t(f"✓ Opened PrismQuant Dashboard: {url}", f"✓ 已打开 PrismQuant 监控看板：{url}"), style="green")
        return 0

    def _security_audit_chain(self):
        from quant_system.security.audit_chain import TamperEvidentAuditChain

        if self.secrets_path is not None or self.kill_switch_path != KILL_SWITCH_PATH:
            return TamperEvidentAuditChain(self.kill_switch_path.parent / "security_audit_chain.jsonl")
        return TamperEvidentAuditChain()

    def _cmd_kill(self, args: list[str], _as_json: bool) -> int:
        from quant_system.secrets_store import default_secrets_path, get_vault_for_secrets_path

        reason = " ".join(args).strip() or "Manual kill-switch triggered via PrismQuant CLI"
        p = _runner.enable_kill_switch(reason, path=self.kill_switch_path)
        sec_path = self.secrets_path if self.secrets_path is not None else default_secrets_path()
        vault = get_vault_for_secrets_path(sec_path)
        if vault.is_enrolled():
            vault.seal_and_zeroize(emergency=True, reason="console_kill")
            downgrade_to_paper_atomic(self.config_path)
            self._security_audit_chain().record(
                "KILL_SWITCH_ACTIVATED",
                "CRITICAL",
                {"source": "cli_console", "vault_emergency_sealed": True},
            )
        self.out(self._t(f"! KILL_SWITCH activated ({p}). All new entries halted.", f"! 已激活紧急停止开关 KILL_SWITCH ({p})，禁止一切新开仓。"), style="bold red")
        return 0

    def _cmd_resume(self, args: list[str], _as_json: bool) -> int:
        from quant_system.engine.journal import sanitize_text
        from quant_system.secrets_store import (
            default_secrets_path,
            get_vault_for_secrets_path,
        )
        from quant_system.security.sovereign_vault import VaultError

        sec_path = self.secrets_path if self.secrets_path is not None else default_secrets_path()
        vault = get_vault_for_secrets_path(sec_path)
        vault_st = vault.status()

        if vault.is_enrolled() and (vault_st.get("emergency_locked") or _runner.is_kill_switch_active(self.kill_switch_path)):
            audit = self._security_audit_chain()
            vault._audit_chain = audit
            if len(args) < 2:
                audit.record(
                    "KILL_SWITCH_RESUME_DENIED",
                    "WARNING",
                    {"source": "cli_console", "reason": "missing_mfa_or_factor"},
                )
                self.out(
                    self._t(
                        "✗ Emergency lock active: direct `resume` rejected. Run `resume <6-digit-TOTP> <master_password>` or recover via Web Dashboard.",
                        "✗ 紧急强锁保护中，禁止无凭证解除：请执行 `resume <6位动态码> <交易主密码>` 或前往 Web 看板完成双因子恢复。",
                    ),
                    style="bold red",
                )
                return 2

            totp_code = str(args[0]).strip()
            if str(args[1]).strip() == "--pqkey" and len(args) >= 3:
                auth_method = "recovery_key"
                pq_raw = str(args[2]).strip()
                pq_path = Path(pq_raw)
                recovery_key = pq_path.read_text(encoding="utf-8") if pq_path.is_file() else pq_raw
                master_password = ""
            else:
                auth_method = "password"
                master_password = str(args[1])
                recovery_key = ""

            try:
                vault.unseal(
                    totp_code=totp_code,
                    auth_method=auth_method,
                    master_password=master_password,
                    recovery_key=recovery_key,
                    is_emergency_recovery=True,
                )
            except (VaultError, ValueError) as err:
                err_code = str(getattr(err, "code", "") or "")
                if err_code in {"VAULT_BRUTE_FORCE_LOCKED", "VAULT_LOCKED"} or "VAULT_BRUTE_FORCE_LOCKED" in str(err):
                    downgrade_to_paper_atomic(self.config_path)
                    _runner.enable_kill_switch("安全金库连续认证失败触发 3600 秒防爆破严格锁定", path=self.kill_switch_path)
                    self.out(
                        self._t(
                            f"! SECURITY ALERT: Brute-force hard lockout (3600s) active; vault ciphertext preserved: {sanitize_text(str(err))}",
                            f"! 安全警报：连续认证失败已触发 3600 秒严格防爆破锁定（金库密文完好保留）：{sanitize_text(str(err))}",
                        ),
                        style="bold red",
                    )
                    return 2
                audit.record(
                    "KILL_SWITCH_RESUME_DENIED",
                    "WARNING",
                    {"source": "cli_console", "auth_method": auth_method, "reason": str(err)},
                )
                self.out(
                    self._t(
                        f"✗ Resume denied: {sanitize_text(str(err))}",
                        f"✗ 拒绝解除急停：{sanitize_text(str(err))}",
                    ),
                    style="bold red",
                )
                return 2

            _runner.disable_kill_switch(self.kill_switch_path)
            audit.record(
                "KILL_SWITCH_RESUMED",
                "INFO",
                {"source": "cli_console", "auth_method": auth_method},
            )
            self.out(
                self._t("✓ MFA verified. KILL_SWITCH cleared.", "✓ 双因子校验通过，已解除紧急停止开关（KILL_SWITCH）。"),
                style="green",
            )
            return 0

        _runner.disable_kill_switch(self.kill_switch_path)
        self.out(self._t("✓ KILL_SWITCH cleared.", "✓ 已解除紧急停止开关（KILL_SWITCH）。"), style="green")
        return 0

    def _cmd_backtest(self, args: list[str], _as_json: bool) -> int:
        mode = args[0].strip().lower() if args else "h35"
        if mode not in AUDIT_REGISTRY:
            self.out(
                self._t(
                    f"Unknown backtest id `{mode}`. Examples: h35, h19, h20, h21, h15, h9, h7, h5 ({len(AUDIT_REGISTRY)} registered).",
                    f"未知回测编号 `{mode}`，支持示例：h35, h19, h20, h21, h15, h9, h7, h5（共 {len(AUDIT_REGISTRY)} 项）。",
                ),
                style="yellow",
            )
            return 1
        self.out(
            self._t(
                f"Running read-only audit backtest `{mode}` (zero writes, never touches holdout/)...",
                f"正在只读重算登记回测 `{mode}`（不写试验台账、不触碰 holdout/）...",
            ),
            style="bright_black",
        )
        from quant_system.__main__ import main as cli_main

        return cli_main(["backtest", "--mode", mode])

    def _cmd_validate(self, _args: list[str], as_json: bool) -> int:
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        _st, lg_p, ld_p, _gen = self._runtime_paths(cfg)
        res = _paper_val.validate_paper(logs_dir=ld_p, ledger_path=lg_p)
        if as_json:
            self.out(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        self.out_panel(
            self._t("3-Month Paper Validation Gate", "3 个月模拟盘验收结论"),
            [
                f"{self._t('Result', '是否通过')}   : {self._t('[PASS]', '【通过】') if res.get('pass') else self._t('[PENDING]', '【未达标】')}",
                f"{self._t('Progress', '运行进度')} : Cal {res.get('calendar_days', 0)}/{res.get('min_calendar_days', 90)}d · Trad {res.get('trading_days', 0)}/{res.get('min_trading_days', 60)}d",
                f"{self._t('Details', '原因详情')}  : {'; '.join(res.get('reasons') or [self._t('All checks passed', '全部指标合格')])}",
            ],
        )
        return 0 if res.get("pass") else 1

    def _cmd_evolve(self, _args: list[str], as_json: bool) -> int:
        from quant_system.__main__ import main as cli_main

        return cli_main(["evolve-report", "--json"] if as_json else ["evolve-report"])

    def _cmd_health(self, _args: list[str], _as_json: bool) -> int:
        from quant_system.__main__ import cmd_health

        return cmd_health()

    def _cmd_config(self, args: list[str], _as_json: bool) -> int:
        sub = args[0].lower() if args else "show"
        if sub == "reset":
            _rt_cfg.save_runtime_config(UserRuntimeConfig(), self.config_path)
            self.out(self._t("✓ Runtime config reset to factory defaults (DPAPI secrets preserved).", "✓ 运行期配置已重置为出厂默认（DPAPI 密钥库保持不动）。"), style="green")
            return 0
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        self.out(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2))
        return 0

    def _cmd_commands(self, _args: list[str], as_json: bool) -> int:
        from quant_system.dashboard.routes_security import _load_project_manuals

        docs = _load_project_manuals()
        if as_json:
            self.out(json.dumps({"user_manual_path": docs["user_manual_path"], "cli_commands": docs["cli_commands"]}, ensure_ascii=False, indent=2))
            return 0
        rows: list[list[str]] = []
        for grp in docs["cli_commands"]:
            gname = str(grp.get("group") or "")
            for item in grp.get("items") or []:
                rows.append([gname, str(item.get("label") or ""), str(item.get("cmd") or ""), str(item.get("desc") or "")])
        self.out_table(
            self._t(
                "PrismQuant CLI Launch & Operations Manual (docs/USER_MANUAL.md)",
                "PrismQuant 命令行启动与运维速查手册（完整文档见 docs/USER_MANUAL.md）",
            ),
            [self._t("Group", "分类"), self._t("Action", "功能"), self._t("Command", "标准命令"), self._t("Notes", "说明")],
            rows,
        )
        self.out(
            self._t(
                "Tip: Without activated venv on Windows, prefix with `.\\.venv\\Scripts\\python.exe -m prismquant ...`",
                "提示：Windows 未激活虚拟环境时，可将 `prismquant` 替换为 `.\\.venv\\Scripts\\python.exe -m prismquant`。",
            ),
            style="bright_black",
        )
        return 0

    def _cmd_live_manual(self, _args: list[str], as_json: bool) -> int:
        from quant_system.dashboard.routes_security import _load_project_manuals

        docs = _load_project_manuals()
        md = str(docs.get("live_manual_md") or "").strip()
        if as_json:
            self.out(json.dumps({"live_manual_path": docs["live_manual_path"], "content": md}, ensure_ascii=False, indent=2))
            return 0
        if not md:
            self.out(self._t("Live trading manual not found.", "未找到 docs/LIVE_TRADING_MANUAL.md。"), style="yellow")
            return 1
        self.out_callout(
            self._t(
                "PrismQuant Live Trading Manual (Mandatory Reading Before Live Mode)",
                "PrismQuant 实盘交易手册（开启实盘前必读 · docs/LIVE_TRADING_MANUAL.md）",
            ),
            md.splitlines(),
            accent="#f59e0b",
        )
        return 0

    def _cmd_tutorial(self, _args: list[str], as_json: bool) -> int:
        from quant_system.dashboard.routes_security import _load_project_manuals

        docs = _load_project_manuals()
        md = str(docs.get("tutorial_md") or "").strip()
        if as_json:
            self.out(json.dumps({"tutorial_path": docs["tutorial_path"], "content": md}, ensure_ascii=False, indent=2))
            return 0
        if not md:
            self.out(self._t("Beginner tutorial not found.", "未找到 docs/BEGINNER_TUTORIAL.md。"), style="yellow")
            return 1
        self.out_callout(
            self._t(
                "PrismQuant Beginner's Guide (docs/BEGINNER_TUTORIAL.md)",
                "PrismQuant 新人从零使用教程（docs/BEGINNER_TUTORIAL.md）",
            ),
            md.splitlines(),
            accent="#3b82f6",
        )
        return 0

    def _cmd_schwab(self, args: list[str], as_json: bool) -> int:
        from quant_system.broker import schwab_oauth

        sub = args[0].lower() if args else "auth"
        if sub == "status":
            has_creds = schwab_oauth.has_app_credentials()
            is_ready = schwab_oauth.ready()
            payload = {"venue": "schwab", "has_app_credentials": has_creds, "schwab_oauth_ready": is_ready}
            if as_json:
                self.out(json.dumps(payload, ensure_ascii=False, indent=2))
                return 0
            status_txt = (
                self._t("OAuth Token READY (valid)", "OAuth 令牌已就绪")
                if is_ready
                else self._t("OAuth Token MISSING/EXPIRED — run `schwab auth`", "OAuth 令牌未就绪或已过期 — 请输入 `schwab auth` 重新授权")
            )
            self.out(f"Charles Schwab: creds={'OK' if has_creds else 'MISSING'} | {status_txt}", style="green" if is_ready else "yellow")
            return 0

        if sub in {"auth", "connect", "reauth", "login"}:
            self.out(self._t("Launching Charles Schwab OAuth2 re-authorization flow...", "正在启动嘉信理财 (Charles Schwab) OAuth2 重新授权向导..."), style="cyan")
            from quant_system.tools.connect_schwab import main as connect_main

            return int(connect_main())

        self.out(self._t("Usage: schwab auth | schwab status", "用法：schwab auth（重新授权嘉信） | schwab status（查看令牌状态）"), style="yellow")
        return 1

    def _cmd_wizard(self, args: list[str], _as_json: bool) -> int:
        target = args[0].lower() if args else "all"
        if target in {"all", "venue"}:
            venues = list(VENUE_PRESETS.keys())
            self.out(self._t("\n--- Setup Wizard 1/2: Brokerage / Crypto Venue ---", "\n--- 向导 1/2：配置证券或加密渠道 ---"))
            for idx, vid in enumerate(venues, 1):
                self.out(f"  [{idx}] {vid} — {venue_label(vid, VENUE_PRESETS[vid]['label'], self.lang)}")
            raw_v = self.input_fn(self._t(f"Select venue [1-{len(venues)}, Enter to skip]: ", f"选择渠道编号 [1-{len(venues)}，回车跳过]：")).strip()
            if raw_v.isdigit() and 1 <= int(raw_v) <= len(venues):
                vid = venues[int(raw_v) - 1]
                self._cmd_guide([vid], False)
                patch_cfg: dict[str, Any] = {"venue": vid}
                sec_dict: dict[str, str] = {}
                if vid == "ibkr":
                    gw = self.input_fn(self._t("IBKR Gateway URL [Enter for https://127.0.0.1:5000/v1/api]: ", "IBKR Client Portal 网关地址 [回车默认 https://127.0.0.1:5000/v1/api]：")).strip()
                    if gw:
                        patch_cfg["ibkr_gateway_url"] = gw
                for sf in VENUE_PRESETS[vid].get("secret_fields") or []:
                    val = self.input_fn(
                        self._t(f"Enter {sf['key']} (Enter to skip for zero-key crypto paper): ", f"输入 {sf['label']}（模拟盘加密现货可直接回车跳过）：")
                    ).strip()
                    if val:
                        sec_dict[str(sf["key"])] = val
                apply_settings_update({"config": patch_cfg, "secrets": sec_dict}, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(self._t(f"✓ Venue saved as {vid.upper()}.", f"✓ 渠道已保存为 {vid.upper()}。"), style="green")

        if target in {"all", "llm"}:
            providers = list(LLM_PROVIDER_PRESETS.keys())
            self.out(self._t("\n--- Setup Wizard 2/2: AI Model Gateway (2026-11) ---", "\n--- 向导 2/2：配置 AI 模型网关（2026-11 最新）---"))
            for idx, pid in enumerate(providers, 1):
                self.out(f"  [{idx}] {pid} — {llm_label(pid, LLM_PROVIDER_PRESETS[pid]['label'], self.lang)}")
            raw_p = self.input_fn(self._t(f"Select AI provider [1-{len(providers)}, Enter to skip]: ", f"选择 AI 厂商编号 [1-{len(providers)}，回车跳过]：")).strip()
            if raw_p.isdigit() and 1 <= int(raw_p) <= len(providers):
                pid = providers[int(raw_p) - 1]
                self._cmd_guide([pid], False)
                preset = LLM_PROVIDER_PRESETS[pid]
                model = self.input_fn(
                    self._t(f"Model ID [Enter for {preset['default_model'] or 'custom'}]: ", f"模型名称 [回车默认 {preset['default_model'] or '自定义'}]：")
                ).strip() or preset["default_model"]
                sec_dict = {}
                if preset.get("secret_name"):
                    key_val = self.input_fn(self._t("Enter API Key (Enter to keep existing): ", "输入 API Key（直接回车保持现有密钥不变）：")).strip()
                    if key_val:
                        sec_dict[str(preset["secret_name"])] = key_val
                apply_settings_update(
                    {"config": {"llm_provider": pid, "llm_model": model}, "secrets": sec_dict},
                    config_path=self.config_path,
                    secrets_path=self.secrets_path,
                )
                self.out(self._t(f"✓ AI gateway saved as {pid} ({model}).", f"✓ AI 网关已保存为 {pid} ({model})。"), style="green")
        return 0

    def _beginner_step(self) -> bool:
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        kill_on = _runner.is_kill_switch_active(self.kill_switch_path)
        self.out_panel(
            self._t(
                f"PrismQuant {VERSION_DISPLAY} · Beginner Mode (type `pro` for Pro Mode)",
                f"PrismQuant {VERSION_DISPLAY} · 新手模式（输入 pro 切回专业模式）",
            ),
            [
                f"{self._t('Active Venue', '当前激活渠道')} : {venue_label(cfg.venue, VENUE_PRESETS[cfg.venue]['label'], self.lang)}",
                f"{self._t('AI Gateway', '当前 AI 网关')} : {llm_label(cfg.llm_provider, LLM_PROVIDER_PRESETS[cfg.llm_provider]['label'], self.lang)} ({cfg.resolved_llm_model()})",
                f"{self._t('Strategy', '当前运行策略')}     : {cfg.strategy_mode} · {self._t('Kill', '急停')}={self._t('ACTIVE', '已激活') if kill_on else self._t('OK', '正常')}",
                "------------------------------------------------------",
                self._t("  [1] Broker / Spot Crypto Setup Wizard & Guide", "  [1] 券商 / 加密交易所接入引导与配置（含教程）"),
                self._t("  [2] AI Model Gateway Setup (DeepSeek V4.1 / GPT-6 / Claude 5.5 / Ollama)", "  [2] AI 模型网关配置（DeepSeek V4.1 / GPT-6 / Claude 5.5 / Ollama）"),
                self._t("  [3] Inspect Live Account, Positions & Preflight Doctor", "  [3] 查看实时账户、持仓与零费用自检"),
                self._t("  [4] Test Venue & AI Connectivity ($0 Read-Only)", "  [4] 测试当前渠道与 AI 连通性（$0 只读）"),
                self._t("  [5] Toggle Emergency Kill-Switch (KILL_SWITCH)", "  [5] 切换紧急停止开关（KILL_SWITCH）"),
                self._t("  [lang] Switch Language (en / zh-CN / zh-TW)", "  [lang] 切换界面语言（en / zh-CN / zh-TW）"),
                self._t("  [pro] Switch to Pro Mode", "  [pro] 切换到【专业模式】"),
                self._t("  [0] Exit", "  [0] 退出"),
            ],
        )
        try:
            ans = self.input_fn(self._t("Choose [0-5 / lang / pro]: ", "新手向导选择 [0-5 / lang / pro]：")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        if ans in {"0", "q", "exit", "quit"}:
            return False
        if ans in {"pro", "mode pro", "dev", "mode dev"}:
            self._cmd_mode(["pro"], False)
            return True
        if ans == "lang":
            nxt = {"en": "zh-CN", "zh-CN": "zh-TW", "zh-TW": "en"}.get(self.lang, "en")
            self._cmd_lang([nxt], False)
            return True
        if ans == "1":
            self._cmd_wizard(["venue"], False)
        elif ans == "2":
            self._cmd_wizard(["llm"], False)
        elif ans == "3":
            self._cmd_status([], False)
            self._cmd_positions([], False)
            self._cmd_doctor([], False)
        elif ans == "4":
            self._cmd_llm(["test"], False)
            self._cmd_venue(["test"], False)
        elif ans == "5":
            if kill_on:
                self._cmd_resume([], False)
            else:
                self._cmd_kill([], False)
        else:
            self.execute_line(ans)
        return True

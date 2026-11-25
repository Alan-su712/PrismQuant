"""PrismQuant (棱镜量化) V4.5 · 交互式 CLI 操作台。

支持零代码可视化管理：
  1. 8 大主流 AI 大模型网关切换、API Key DPAPI 加密录入与连通性实测
  2. 5 大证券/加密渠道（Schwab / IBKR / Binance / Bybit / OKX）切换、凭据配置与只读测速
  3. 模拟盘策略、虚拟本金、7×24 加密标的池设置
  4. 紧急停止开关（KILL_SWITCH）一键切换与系统体检摘要
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from quant_system.engine.paper_validation import paper_progress
from quant_system.engine.runner import disable_kill_switch, enable_kill_switch, is_kill_switch_active
from quant_system.llm.provider_gateway import test_llm_connection
from quant_system.runtime_config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
    load_runtime_config,
    save_runtime_config,
)
from quant_system.secrets_store import delete_secret, get_secret_masked, set_secret
from quant_system.strategy.registry import strategy_choices
from quant_system.venues.factory import test_venue_connection


def build_settings_snapshot(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict:
    """构建供 CLI 操作台与 Web 设置抽屉共用的安全配置快照（永不暴露任何密钥明文）。"""
    cfg = load_runtime_config(config_path)

    llm_presets_out: dict[str, dict] = {}
    for pid, meta in LLM_PROVIDER_PRESETS.items():
        sec_name = str(meta.get("secret_name") or "")
        env_var = str(meta.get("env_var") or "") or None
        key_info = (
            get_secret_masked(sec_name, env_var=env_var, path=secrets_path)
            if sec_name
            else {"configured": True, "masked": "免密钥", "source": "local"}
        )
        llm_presets_out[pid] = {
            "id": pid,
            "label": meta["label"],
            "base_url": meta["base_url"],
            "default_model": meta["default_model"],
            "requires_key": bool(meta.get("requires_key", True)),
            "secret_name": sec_name,
            "env_var": env_var or "",
            "key_status": key_info,
        }

    schwab_oauth_ready = False
    try:
        from quant_system.broker import schwab_oauth

        schwab_oauth_ready = bool(schwab_oauth.ready())
    except Exception:  # noqa: BLE001
        schwab_oauth_ready = False

    venue_presets_out: dict[str, dict] = {}
    for vid, vmeta in VENUE_PRESETS.items():
        fields_out: list[dict] = []
        all_configured = True
        for sf in vmeta.get("secret_fields") or []:
            st = get_secret_masked(sf["key"], env_var=sf.get("env") or None, path=secrets_path)
            fields_out.append({
                "key": sf["key"],
                "env": sf.get("env") or "",
                "label": sf["label"],
                "status": st,
            })
            if not st["configured"] and "可选" not in str(sf["label"]):
                all_configured = False
        if vid == "schwab":
            ready_flag = schwab_oauth_ready or all_configured
        elif vid == "ibkr":
            ready_flag = True
        else:
            ready_flag = all_configured
        venue_presets_out[vid] = {
            "id": vid,
            "label": vmeta["label"],
            "market_track": vmeta["market_track"],
            "default_base_url": vmeta.get("default_base_url") or "",
            "supports_public_quotes_without_key": bool(vmeta.get("supports_public_quotes_without_key", False)),
            "session_24_7": bool(vmeta.get("session_24_7", False)),
            "spot_only": bool(vmeta.get("spot_only", True)),
            "credentials_configured": ready_flag,
            "schwab_oauth_ready": schwab_oauth_ready if vid == "schwab" else None,
            "secret_fields": fields_out,
        }

    return {
        "config": cfg.to_dict(),
        "resolved_llm_base_url": cfg.resolved_llm_base_url(),
        "resolved_llm_model": cfg.resolved_llm_model(),
        "llm_presets": llm_presets_out,
        "venue_presets": venue_presets_out,
        "strategies": list(strategy_choices()),
    }


def apply_settings_update(
    payload: dict,
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict:
    """安全应用来自 Web 设置抽屉或 CLI 的配置与密钥更新（空字符串密钥自动跳过不覆盖）。"""
    current = load_runtime_config(config_path).to_dict()

    cfg_patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    merged = dict(current)
    allowed_cfg_keys = {
        "llm_provider",
        "llm_model",
        "llm_base_url",
        "llm_enabled",
        "llm_cost_cap_usd",
        "market_track",
        "venue",
        "strategy_mode",
        "paper_capital_usd",
        "crypto_universe",
        "ibkr_gateway_url",
        "ibkr_verify_ssl",
        "ibkr_account_id",
        "venue_base_url",
    }
    for k in allowed_cfg_keys:
        if k in cfg_patch:
            merged[k] = cfg_patch[k]

    # 若用户切换了厂商且未显式指定模型，自动填入新厂商默认模型
    if "llm_provider" in cfg_patch and str(cfg_patch["llm_provider"]).strip().lower() != current["llm_provider"]:
        if not str(cfg_patch.get("llm_model") or "").strip():
            merged["llm_model"] = ""
        if "llm_base_url" not in cfg_patch:
            merged["llm_base_url"] = ""

    # 若用户切换了 venue，自动联动 market_track 并清理跨渠道残留自定义网关地址
    if "venue" in cfg_patch:
        v_id = str(cfg_patch["venue"] or "").strip().lower()
        if v_id in VENUE_PRESETS:
            merged["market_track"] = VENUE_PRESETS[v_id]["market_track"]
            if v_id != current["venue"] and not str(cfg_patch.get("venue_base_url") or "").strip():
                merged["venue_base_url"] = ""
            if v_id in {"schwab", "ibkr"}:
                merged["venue_base_url"] = ""

    new_cfg = UserRuntimeConfig.from_dict(merged)
    save_runtime_config(new_cfg, config_path)

    # 安全写入非空密钥至 Windows DPAPI（白名单校验，防止写入任意键名）
    allowed_secret_keys: set[str] = set()
    for m in LLM_PROVIDER_PRESETS.values():
        if m.get("secret_name"):
            allowed_secret_keys.add(str(m["secret_name"]))
    for v in VENUE_PRESETS.values():
        for sf in v.get("secret_fields") or []:
            allowed_secret_keys.add(str(sf["key"]))

    secrets_in = payload.get("secrets")
    if isinstance(secrets_in, dict):
        for skey, sval in secrets_in.items():
            if skey not in allowed_secret_keys:
                continue
            txt = str(sval or "").strip()
            if txt:
                set_secret(skey, txt, path=secrets_path)
                # 同步嘉信 App Key/Secret 到 schwab_oauth 存储（如两个都已配置）
                if skey in {"schwab_client_id", "schwab_client_secret"}:
                    try:
                        from quant_system.broker import schwab_oauth
                        from quant_system.secrets_store import get_secret

                        cid = get_secret("schwab_client_id", env_var="SCHWAB_CLIENT_ID", path=secrets_path)
                        csec = get_secret("schwab_client_secret", env_var="SCHWAB_CLIENT_SECRET", path=secrets_path)
                        if cid and csec:
                            schwab_oauth.save_app_credentials(cid, csec)
                    except Exception:  # noqa: BLE001
                        pass

    clear_list = payload.get("clear_secrets")
    if isinstance(clear_list, list):
        for skey in clear_list:
            if str(skey) in allowed_secret_keys:
                delete_secret(str(skey), path=secrets_path)

    return build_settings_snapshot(config_path=config_path, secrets_path=secrets_path)


def run_cli_console(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
    kill_switch_path: Path | None = None,
    input_fn: Callable[[str], str] = input,
    print_fn: Callable[[str], None] = print,
) -> int:
    """运行 PrismQuant 终端交互式操作台。"""
    eff_cfg_path = Path(config_path or DEFAULT_RUNTIME_CONFIG_PATH)

    while True:
        snap = build_settings_snapshot(config_path=eff_cfg_path, secrets_path=secrets_path)
        cfg = snap["config"]
        llm_p = snap["llm_presets"].get(cfg["llm_provider"], {})
        ven_p = snap["venue_presets"].get(cfg["venue"], {})
        kill_on = is_kill_switch_active(kill_switch_path)
        prog = paper_progress()

        print_fn("\n============================================================")
        print_fn("  PrismQuant (棱镜量化) V4.5 · 交互式 CLI 操作台")
        print_fn("============================================================")
        track_cn = "7×24 加密现货轨" if cfg["market_track"] == "crypto_spot" else "美股常规时段轨"
        llm_mask = (llm_p.get("key_status") or {}).get("masked") or "未配置"
        ven_ok = "已配置凭据" if ven_p.get("credentials_configured") else (
            "免密钥公开行情可用" if ven_p.get("supports_public_quotes_without_key") else "待配置凭据"
        )
        print_fn(f"  当前轨道：{track_cn} ｜ 活跃渠道：{ven_p.get('label', cfg['venue'])} [{ven_ok}]")
        print_fn(
            f"  AI 网关 ：{'启用' if cfg['llm_enabled'] else '关闭'} · {llm_p.get('label', cfg['llm_provider'])} "
            f"({snap['resolved_llm_model']}) ｜ 密钥：{llm_mask} ｜ 预算上限：${cfg['llm_cost_cap_usd']:.2f}"
        )
        print_fn(
            f"  策略本金：{cfg['strategy_mode']} · 模拟本金 ${cfg['paper_capital_usd']:,.0f} ｜ "
            f"3个月验收：{prog['calendar_days']}/{prog['min_calendar_days']} 日历天 · {prog['trading_days']}/{prog['min_trading_days']} 交易日"
        )
        print_fn(f"  急停开关：{'【已激活 · 禁止开新仓】' if kill_on else '正常放行'}")
        print_fn("------------------------------------------------------------")
        print_fn("  [1] 配置 AI 大模型网关（切换厂商 / 录入 API Key / 预算上限）")
        print_fn("  [2] 配置证券与加密渠道（Schwab / IBKR / Binance / Bybit / OKX）")
        print_fn("  [3] 配置策略模式、模拟盘本金与加密标的池")
        print_fn("  [4] 一键测试当前 AI 模型 & 交易渠道连通性（$0 只读探针）")
        print_fn("  [5] 切换紧急停止开关（KILL_SWITCH）")
        print_fn("  [0] 退出操作台")
        print_fn("------------------------------------------------------------")

        try:
            choice = input_fn("请选择操作编号 [0-5]：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print_fn("\n已退出 PrismQuant CLI 操作台。")
            return 0

        if choice in {"0", "q", "exit", "quit"}:
            print_fn("已退出 PrismQuant CLI 操作台。")
            return 0

        if choice == "1":
            providers = list(LLM_PROVIDER_PRESETS.keys())
            print_fn("\n--- 可选 AI 模型厂商 ---")
            for idx, pid in enumerate(providers, start=1):
                pm = snap["llm_presets"][pid]
                st = pm["key_status"]["masked"] or "未配置"
                mark = "*" if pid == cfg["llm_provider"] else " "
                print_fn(f"  [{idx}]{mark} {pm['label']} (默认模型: {pm['default_model'] or '自定义'} | 密钥: {st})")
            raw_idx = input_fn(f"输入厂商编号 [1-{len(providers)}，回车保持 {cfg['llm_provider']}]：").strip()
            sel_provider = cfg["llm_provider"]
            if raw_idx.isdigit() and 1 <= int(raw_idx) <= len(providers):
                sel_provider = providers[int(raw_idx) - 1]

            preset = LLM_PROVIDER_PRESETS[sel_provider]
            def_model = cfg["llm_model"] if sel_provider == cfg["llm_provider"] else preset["default_model"]
            sel_model = input_fn(f"输入模型名称 [回车默认 {def_model}]：").strip() or def_model

            sel_url = cfg["llm_base_url"] if sel_provider == cfg["llm_provider"] else ""
            if sel_provider == "custom":
                sel_url = input_fn(f"输入 OpenAI 兼容接口完整 URL [{sel_url or 'https://.../v1/chat/completions'}]：").strip() or sel_url

            raw_cap = input_fn(f"输入累计费用硬上限 USD [回车保持 {cfg['llm_cost_cap_usd']:.2f}]：").strip()
            cap_val = cfg["llm_cost_cap_usd"]
            if raw_cap:
                try:
                    cap_val = max(0.5, float(raw_cap))
                except ValueError:
                    pass

            sec_dict: dict[str, str] = {}
            if preset.get("secret_name"):
                raw_key = input_fn("输入 API Key（直接回车保持现有加密密钥不变）：").strip()
                if raw_key:
                    sec_dict[str(preset["secret_name"])] = raw_key

            en_in = input_fn(f"是否启用 AI 风险灯？[Y/n，当前 {'Y' if cfg['llm_enabled'] else 'N'}]：").strip().lower()
            llm_en = cfg["llm_enabled"] if not en_in else (en_in not in {"n", "no", "0", "false"})

            apply_settings_update(
                {
                    "config": {
                        "llm_provider": sel_provider,
                        "llm_model": sel_model,
                        "llm_base_url": sel_url,
                        "llm_cost_cap_usd": cap_val,
                        "llm_enabled": llm_en,
                    },
                    "secrets": sec_dict,
                },
                config_path=eff_cfg_path,
                secrets_path=secrets_path,
            )
            print_fn("✓ AI 大模型配置已加密保存。")

        elif choice == "2":
            venues = list(VENUE_PRESETS.keys())
            print_fn("\n--- 可选证券与加密交易渠道 ---")
            for idx, vid in enumerate(venues, start=1):
                vm = snap["venue_presets"][vid]
                mark = "*" if vid == cfg["venue"] else " "
                tag = "7×24 现货" if vm["session_24_7"] else "美股时段"
                print_fn(f"  [{idx}]{mark} {vm['label']} [{tag}]")
            raw_v = input_fn(f"输入渠道编号 [1-{len(venues)}，回车保持 {cfg['venue']}]：").strip()
            sel_venue = cfg["venue"]
            if raw_v.isdigit() and 1 <= int(raw_v) <= len(venues):
                sel_venue = venues[int(raw_v) - 1]

            v_meta = VENUE_PRESETS[sel_venue]
            patch_cfg: dict = {"venue": sel_venue, "market_track": v_meta["market_track"]}
            sec_dict = {}

            if sel_venue == "ibkr":
                gw = input_fn(f"IBKR Client Portal 网关地址 [回车默认 {cfg['ibkr_gateway_url']}]：").strip()
                if gw:
                    patch_cfg["ibkr_gateway_url"] = gw
            for sf in v_meta.get("secret_fields") or []:
                val = input_fn(f"输入 {sf['label']}（回车保持原加密值不变）：").strip()
                if val:
                    sec_dict[str(sf["key"])] = val

            apply_settings_update(
                {"config": patch_cfg, "secrets": sec_dict},
                config_path=eff_cfg_path,
                secrets_path=secrets_path,
            )
            print_fn(f"✓ 交易渠道已切换并保存为：{v_meta['label']}。")

        elif choice == "3":
            strats = list(strategy_choices())
            print_fn("\n可选策略模式：" + ", ".join(strats))
            s_in = input_fn(f"输入策略名称 [回车保持 {cfg['strategy_mode']}]：").strip()
            patch_cfg = {}
            if s_in in strats:
                patch_cfg["strategy_mode"] = s_in
            cap_in = input_fn(f"新建模拟盘虚拟本金 USD [回车保持 {cfg['paper_capital_usd']:.0f}]：").strip()
            if cap_in:
                try:
                    patch_cfg["paper_capital_usd"] = max(100.0, float(cap_in))
                except ValueError:
                    pass
            c_syms = input_fn(
                f"7×24 加密现货池（逗号分隔，回车保持 {','.join(cfg['crypto_universe'][:5])}...）："
            ).strip()
            if c_syms:
                patch_cfg["crypto_universe"] = [x.strip().upper() for x in c_syms.split(",") if x.strip()]
            if patch_cfg:
                apply_settings_update({"config": patch_cfg}, config_path=eff_cfg_path, secrets_path=secrets_path)
                print_fn("✓ 策略与模拟盘参数已保存。")

        elif choice == "4":
            cur_cfg = load_runtime_config(eff_cfg_path)
            print_fn("\n正在测试 AI 模型网关连通性...")
            llm_res = test_llm_connection(cur_cfg, secrets_path=secrets_path)
            print_fn(f"  AI 网关结果：{'[通过]' if llm_res.get('ok') else '[失败]'} {llm_res.get('message', '')}")
            print_fn(f"正在测试交易渠道 ({cur_cfg.venue}) 行情/账户连通性...")
            ven_res = test_venue_connection(cur_cfg.venue, cur_cfg, secrets_path=secrets_path)
            print_fn(f"  渠道测试结果：{'[通过]' if ven_res.get('ok') else '[失败]'} {ven_res.get('message', '')}")

        elif choice == "5":
            if kill_on:
                disable_kill_switch(kill_switch_path)
                print_fn("✓ 已解除紧急停止开关（KILL_SWITCH）。")
            else:
                enable_kill_switch("CLI 操作台手动触发紧急停止", path=kill_switch_path)
                print_fn("! 已激活紧急停止开关（KILL_SWITCH），禁止一切开新仓。")
        else:
            print_fn("无效选项，请输入 0-5。")

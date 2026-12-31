"""三阶段盲测 LLM 超级预测员 + 贝叶斯概率校准 + 二元 1/4 凯利公式下注器。"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_SCAN_PATH
from quant_system.prediction.fee_model import STRESS_COEFFICIENT, fee_assumption, per_share_fee
from quant_system.prediction.polymarket_client import (
    PolymarketClient, book_evidence, simulate_clob_fill, snapshot_book, visible_book,
)
from quant_system.runtime_config import load_runtime_config

# re-exports restored after lint autofix


_TERM_ZH_REPLACEMENTS: tuple[tuple[str, Any], ...] = (
    # 完整常见高发短语优先替换
    (r"\bUS Presidential Election\b|\bU\.S\. Presidential Election\b", "美国总统大选"),
    (r"\bFrench Presidential Election Winner\b", "法国总统大选最终胜者"),
    (r"\bFrench Presidential Election\b", "法国总统大选"),
    (r"\bpresidential election\b", "总统大选"),
    (r"\bRepublican Presidential Nominee\b", "共和党总统候选人提名"),
    (r"\bDemocratic Presidential Nominee\b", "民主党总统候选人提名"),
    (r"\bDemocratic presidential nomination\b", "民主党总统候选人提名"),
    (r"\bRepublican presidential nomination\b", "共和党总统候选人提名"),
    (r"\bFed Decision\b", "美联储利率决议"),
    (r"\bFederal Reserve\b|\bthe Fed\b|\bFed\b", "美联储"),
    (r"\bWhich company has (?:the )?best AI model\b", "哪家公司拥有最强 AI 模型"),
    (r"\bElon Musk # tweets\b|\bElon Musk tweets\b", "马斯克推文发布条数"),
    (r"\bthe price of\b", ""),
    (r"\bdrop below\b|\bfall below\b|\bdip below\b", "跌破"),
    (r"\bdip to\b", "跌至"),
    (r"\bbelow\b", "低于"),
    (r"\breach\b", "触及"),
    (r"\bHigher Bracket\b", "高档区间"),
    (r"\binterest rates?\b", "基准利率"),
    (r"\bcut rates?\b|\bcut interest rates?\b", "降息"),
    (r"\braise rates?\b|\bhike rates?\b", "加息"),
    (r"\brates\b", "利率"),
    (r"\bopening weekend box office\b", "首周末票房"),
    (r"\bdomestic box office\b", "北美票房"),
    (r"\bworldwide box office\b", "全球票房"),
    (r"\bbox office\b", "票房"),
    (r"\b(?:the\s+)?(?:top|highest)[- ]grossing movie of\s+(\d{4})\b", r"\1 年票房冠军电影"),
    (r"\bthe top grossing movie of\b|\btop grossing movie of\b|\bhighest-grossing movie of\b", "年度票房冠军电影"),
    (r"\btop grossing\b|\bhighest grossing\b", "票房最高"),
    (r"\bcontinues through\b", "延续至"),
    (r"\bhold through\b|\bholds through\b", "维持至"),
    (r"\bremain in effect through\b", "持续生效至"),
    (r"\bthe average Ornn H100 rental price in\s+(\w+)\s+(\d{4})\b", r"\2 年 \1 Ornn H100 平均算力租金"),
    (r"\bthe average\b|\baverage\b", "平均"),
    (r"\brental price\b", "租金价格"),
    (r"\b(?:the\s+)?leader of Venezuela\s+(?:by the\s+)?end of\s+(\d{4})\b", r"\1 年底前委内瑞拉领导人"),
    (r"\bthe leader of\b|\bleader of\b", "最高领导人"),
    (r"\bthe president of\b|\bpresident of\b", "总统"),
    (r"\bprime minister of\b", "总理"),
    (r"\b(?:by the\s+)?end of\s+(\d{4})\b", r"\1 年底前"),
    (r"\bby the end of\b|\bend of\b", "底前"),
    (r"\bat least\b", "至少达到"),
    (r"\bmore than\b|\bover\b", "超过"),
    (r"\bless than\b|\bunder\b", "低于"),
    (r"\bor more\b", "及以上"),
    (r"\bor less\b", "及以下"),
    (r"\bbefore\b", "之前"),
    (r"\bafter\b", "之后"),
    (r"\bthrough\b", "截至"),
    (r"\bNicol[aá]s Maduro\b", "尼古拉斯·马杜罗"),
    (r"\bVenezuela\b", "委内瑞拉"),
    (r"\bIsrael\s*x\s*Iran\b", "以色列与伊朗"),
    (r"\bIran\s*x\s*Israel\b", "伊朗与以色列"),
    (r"\bIsrael\b", "以色列"),
    (r"\bIran\b", "伊朗"),
    (r"\bUkraine\b", "乌克兰"),
    (r"\bRussia\b", "俄罗斯"),
    (r"\bChina\b", "中国"),
    (r"\bTaiwan\b", "台湾"),
    (r"\bUnited States\b|\bU\.S\.\b|\bUSA\b", "美国"),
    (r"\bDonald Trump\b|\bTrump\b", "特朗普"),
    (r"\bElon Musk\b", "马斯克"),
    (r"\bOpenAI\b", "OpenAI"),
    (r"\bOrnn H100\b", "Ornn H100 算力"),
    (r"\bBitcoin\b|\bBTC\b", "比特币 (BTC)"),
    (r"\bEthereum\b|\bETH\b", "以太坊 (ETH)"),
    (r"\bSolana\b|\bSOL\b", "Solana (SOL)"),
    (r"\bNvidia\b|\bNVDA\b", "英伟达 (NVDA)"),
    (r"\bTesla\b|\bTSLA\b", "特斯拉 (TSLA)"),
    (r"\bApple\b|\bAAPL\b", "苹果 (AAPL)"),
    (r"\bGold\b", "黄金"),
    (r"\bCrude Oil\b|\bWTI\b", "原油"),
    (r"\bRecession\b|\brecession\b", "经济衰退"),
    (r"\binflation\b|\bCPI\b", "通胀/CPI"),
    (r"\bGDP\b", "GDP"),
    (r"\bChampions League\b", "欧冠联赛"),
    (r"\bPremier League\b", "英超联赛"),
    (r"\bWorld Cup\b", "世界杯"),
    (r"\bSuper Bowl\b", "超级碗"),
    (r"\bNBA Finals\b", "NBA 总决赛"),
    (r"\bAcademy Awards\b|\bOscars?\b", "奥斯卡"),
    (r"\bceasefire\b", "停火协议"),
    (r"\bpeace deal\b", "和平协议"),
    (r"\btariffs?\b", "关税"),
    (r"\bsanctions?\b", "制裁"),
    (r"\bgovernment shutdown\b", "政府停摆"),
    (r"\bapprove\b", "批准"),
    (r"\bmillion\b", "百万"),
    (r"\bbillion\b", "十亿"),
    (r"\$(\d+(?:\.\d+)?)m\b", r"\1 百万美元"),
    (r"\$(\d+(?:\.\d+)?)b\b", r"\1 十亿美元"),
    (r"\bin January\s+(\d{4})\b", r"\1 年 1 月"),
    (r"\bin February\s+(\d{4})\b", r"\1 年 2 月"),
    (r"\bin March\s+(\d{4})\b", r"\1 年 3 月"),
    (r"\bin April\s+(\d{4})\b", r"\1 年 4 月"),
    (r"\bin May\s+(\d{4})\b", r"\1 年 5 月"),
    (r"\bin June\s+(\d{4})\b", r"\1 年 6 月"),
    (r"\bin July\s+(\d{4})\b", r"\1 年 7 月"),
    (r"\bin August\s+(\d{4})\b", r"\1 年 8 月"),
    (r"\bin September\s+(\d{4})\b", r"\1 年 9 月"),
    (r"\bin October\s+(\d{4})\b", r"\1 年 10 月"),
    (r"\bin November\s+(\d{4})\b", r"\1 年 11 月"),
    (r"\bin December\s+(\d{4})\b", r"\1 年 12 月"),
    (r"\bJanuary\s+(\d{1,2})\b", r"1 月 \1 日"),
    (r"\bFebruary\s+(\d{1,2})\b", r"2 月 \1 日"),
    (r"\bMarch\s+(\d{1,2})\b", r"3 月 \1 日"),
    (r"\bApril\s+(\d{1,2})\b", r"4 月 \1 日"),
    (r"\bMay\s+(\d{1,2})\b", r"5 月 \1 日"),
    (r"\bJune\s+(\d{1,2})\b", r"6 月 \1 日"),
    (r"\bJuly\s+(\d{1,2})\b", r"7 月 \1 日"),
    (r"\bAugust\s+(\d{1,2})\b", r"8 月 \1 日"),
    (r"\bSeptember\s+(\d{1,2})\b", r"9 月 \1 日"),
    (r"\bOctober\s+(\d{1,2})\b", r"10 月 \1 日"),
    (r"\bNovember\s+(\d{1,2})\b", r"11 月 \1 日"),
    (r"\bDecember\s+(\d{1,2})\b", r"12 月 \1 日"),
    (r"\bJanuary\b", "1 月"),
    (r"\bFebruary\b", "2 月"),
    (r"\bMarch\b", "3 月"),
    (r"\bApril\b", "4 月"),
    (r"\bMay\b", "5 月"),
    (r"\bJune\b", "6 月"),
    (r"\bJuly\b", "7 月"),
    (r"\bAugust\b", "8 月"),
    (r"\bSeptember\b", "9 月"),
    (r"\bOctober\b", "10 月"),
    (r"\bNovember\b", "11 月"),
    (r"\bDecember\b", "12 月"),
    (r"\bmovie\b|\bfilm\b", "电影"),
    (r"\bgame\b", "比赛"),
    (r"\bprice\b", "价格"),
    (r"\bin\s+(\d{4})\b", r"\1 年"),
    (r"\bof\s+(\d{4})\b", r"\1 年"),
)


def _tidy_zh_question(text: str) -> str:
    out = re.sub(r"\s{2,}", " ", str(text or "")).strip()
    out = out.replace("?", "？").replace("？ ?", "？").replace("？？", "？")
    out = out.replace("是否会达到/成为 至少达到", "是否至少达到")
    out = out.replace("是否会达到/成为 超过", "是否超过")
    out = out.replace("是否会达到/成为 低于", "是否低于")
    out = out.replace("是否会达到/成为 跌破", "是否跌破")
    out = out.replace("是否会达到/成为 被", "是否会被")
    out = out.replace("是否会达到/成为 获", "是否会获")
    out = out.replace("是否会达到/成为 批准", "是否会获批")
    out = out.replace("是否会达到/成为 ", "是否为 ")
    out = out.replace("跌至 低于", "跌破")
    out = out.replace("算力 租金价格", "算力租金")
    out = out.replace("算力 平均算力租金", "平均算力租金")
    out = re.sub(r"\bby\s+(\d+\s*月\s*\d+\s*日),?\s*(\d{4})\b", r"于 \2 年 \1 前", out, flags=re.IGNORECASE)
    out = re.sub(r"\bby\s+(\d+\s*月\s*\d+\s*日)\b", r"于 \1 前", out, flags=re.IGNORECASE)
    out = re.sub(r"\bon\s+(\d+\s*月\s*\d+\s*日),?\s*(\d{4})\b", r"于 \2 年 \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bon\s+(\d+\s*月\s*\d+\s*日)\b", r"于 \1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bin\s+(\d+\s*月)\b", r"于 \1", out, flags=re.IGNORECASE)
    out = re.sub(r"(?<=\d)\s*年\s*(?=\d)", " 年 ", out)
    out = re.sub(r"\bthe\s+", "", out, flags=re.IGNORECASE)
    return out.strip()


def _event_sentence_zh(question: str) -> str:
    """先处理整句，保留期限、方向和数量，避免逐词替换打乱语序。"""
    text = question.rstrip("?").strip()
    for pattern, replacement in (
        (r"US strike on (.+) by (.+)", r"美国会在\2前打击\1吗？"),
        (r"Will the U\.S\. invade (.+) in (\d{4})", r"\2年美国会入侵\1吗？"),
        (r"(.+) out as leader of (.+) by (.+)", r"\1会在\3前卸任\2领导人吗？"),
        (r"(.+) x (.+) effective ceasefire continues through (.+)", r"\1与\2的实际停火会持续至\3吗？"),
        (r"(.+) x (.+) ceasefire continues through (.+)", r"\1与\2的停火会持续至\3吗？"),
        (r"Will the Fed (increase|decrease) interest rates by (\d+) bps after the (.+) meeting",
         r"美联储会在\3会议后\1\2个基点吗？"),
        (r"Will there be no change in Fed interest rates after the (.+) meeting", r"美联储会在\1会议后维持利率不变吗？"),
        (r"Will (.+) have the best AI model at the end of (.+)", r"到\2底，\1会拥有最强的人工智能模型吗？"),
        (r"Will (\d+) (.+) affairs be reported by (.+)", r"截至\3，会有\1起关于\2的绯闻被报道吗？"),
        (r"Will (.+) win on (\d{4}-\d\d-\d\d)", r"\1能在\2的比赛中获胜吗？"),
        (r"Will (.+) vs\. (.+) end in a draw", r"\1与\2会战平吗？"),
        (r"(.+) vs\. (.+): O/U ([\d.]+)", r"\1对阵\2，进球大小盘为\3球"),
        (r"Will the average Ornn (\w+) rental price in (.+) be above (.+)", r"\2的 Ornn \1 平均租金会高于\3吗？"),
        (r"Will Bitcoin (reach|dip to) (\$[\d,.]+) by (.+)", r"比特币会在\3前\1\2吗？"),
        (r"Will Bitcoin (reach|dip to) (\$[\d,.]+) (?:in )?([A-Za-z]+(?: \d+-\d+)?)", r"比特币会在\3 \1\2吗？"),
    ):
        match = re.fullmatch(pattern, text, re.I)
        if match:
            result = match.expand(replacement)
            months = "January February March April May June July August September October November December".split()
            def date_zh(m):
                month, day, last, year = m.groups()
                return ((year + "年" if year else "") + str(months.index(month.title()) + 1) + "月"
                        + (day + "日" if day else "") + ("至" + last + "日" if last else ""))
            result = re.sub(r"(?<![a-z])(" + "|".join(months) + r")(?![a-z])(?: (\d{1,2})(?!\d)(?:-(\d{1,2}))?)?(?:,? (\d{4}))?",
                          date_zh, result, flags=re.I)
            for source, target in (("Cuba", "古巴"), ("US", "美国"), ("Israel", "以色列"), ("Iran", "伊朗"),
                                   ("Miguel Díaz-Canel", "米格尔·迪亚斯-卡内尔"), ("Jensen Huang", "黄仁勋"),
                                   ("Google", "谷歌"), ("Liverpool FC", "利物浦"), ("Hull City AFC", "赫尔城"),
                                   ("Manchester City FC", "曼城"), ("Newcastle United FC", "纽卡斯尔联"),
                                   ("increase", "加息"), ("decrease", "降息"), ("reach", "触及"), ("dip to", "跌至")):
                result = re.sub(r"(?<![a-z])" + re.escape(source) + r"(?![a-z])", target, result, flags=re.I)
            return result
    return ""


def translate_market_question_zh(market: dict[str, Any]) -> tuple[str, str]:
    """$0 离线智能翻译 Polymarket 英文预测问题为通俗中文标题与结算说明（LLM 模式下会由大模型进一步精译）。"""
    q = str(market.get("question") or market.get("event_title") or "").strip()
    days = float(market.get("days_to_expiry") or 30.0)
    end_d = str(market.get("end_date") or "")[:10]
    m_yes = float(market.get("market_prob_yes") or 0.5)

    def _sub_terms(text: str) -> str:
        out = text
        for pat, rep in _TERM_ZH_REPLACEMENTS:
            out = re.sub(pat, rep, out, flags=re.IGNORECASE)
        return _tidy_zh_question(out)

    zh_q = ""
    if market.get("is_crypto_short"):
        sym_raw = str(market.get("underlying_symbol") or "").upper()
        coin_cn = {
            "BTCUSDT": "比特币 (BTC)",
            "ETHUSDT": "以太坊 (ETH)",
            "SOLUSDT": "Solana (SOL)",
            "XRPUSDT": "瑞波币 (XRP)",
            "BNBUSDT": "币安币 (BNB)",
            "DOGEUSDT": "狗狗币 (DOGE)",
        }.get(sym_raw, sym_raw.replace("USDT", "") or "加密资产")
        iv_min = max(1, int(market.get("short_interval_sec") or 300) // 60)
        st_hhmm = str(market.get("event_start_utc") or "")[11:16]
        ed_hhmm = str(market.get("end_date") or "")[11:16]
        win_txt = f"{st_hhmm}–{ed_hhmm} UTC" if (st_hhmm and ed_hhmm) else f"{iv_min}分钟窗口"
        zh_q = f"【{iv_min}分钟涨跌】{coin_cn} {win_txt} 收盘高于开盘？"
        sec_rem = int(market.get("seconds_to_expiry") or 0)
        mm, ss = divmod(max(0, sec_rem), 60)
        summary_zh = (
            f"剩余 {mm:02d}:{ss:02d} 结算 · "
            f"买 UP 看涨({m_yes*100:.1f}¢/份) / 买 DOWN 看跌({(1-m_yes)*100:.1f}¢/份)"
        )
        return zh_q, summary_zh

    # 保留前置来源标签（如 [Deribit期权] / [PrismMind研投] [加密门槛]），单独翻译正文句型
    prefix_tags = ""
    q_body = q
    m_pref = re.match(r"^((?:\[[^\]]+\]\s*)+)(.+)$", q)
    if m_pref:
        prefix_tags = m_pref.group(1).strip() + " "
        q_body = m_pref.group(2).strip()

    m_win = re.match(r"^Will\s+(.+?)\s+win\s+(?:the\s+)?(.+?)\??$", q_body, flags=re.IGNORECASE)
    m_hit = re.match(r"^Will\s+(.+?)\s+(?:reach|hit|exceed|trade above|close above|be above)\s+(.+?)\??$", q_body, flags=re.IGNORECASE)
    m_drop_below = re.match(
        r"^Will\s+(.+?)\s+(?:dip below|drop below|fall below|trade below|close below|be below)\s+(.+?)\??$",
        q_body,
        flags=re.IGNORECASE,
    )
    m_drop = re.match(r"^Will\s+(.+?)\s+(?:dip to|dip|drop to|drop|fall to|fall)\s+(.+?)\??$", q_body, flags=re.IGNORECASE)
    m_cont = re.match(r"^(.+?)\s+continues?\s+through\s+(.+?)\??$", q_body, flags=re.IGNORECASE)
    m_passive = re.match(
        r"^Will\s+(.+?)\s+be\s+(approved|rejected|passed|signed|banned|impeached|indicted|arrested|convicted|"
        r"fired|removed|replaced|elected|nominated|re-elected|released|launched|delayed|canceled|cancelled|"
        r"postponed|extended|reached|lifted|repealed|acquired|merged|listed|delisted)\b(.*?)\??$",
        q_body,
        flags=re.IGNORECASE,
    )
    m_will = re.match(r"^Will\s+(.+?)\s+(be|become|stay|remain|cut|raise|approve|launch|announce|sign|pass|happen|occur|release|strike|invade|resign|leave)\s+(.+?)\??$", q_body, flags=re.IGNORECASE)

    if sentence := _event_sentence_zh(q_body):
        zh_q = prefix_tags + sentence
    elif m_win:
        subj, target = _sub_terms(m_win.group(1)), _sub_terms(m_win.group(2))
        zh_q = f"{prefix_tags}【竞猜胜者】{subj} 能否赢得「{target}」？"
    elif m_hit:
        subj, target = _sub_terms(m_hit.group(1)), _sub_terms(m_hit.group(2))
        zh_q = f"{prefix_tags}【看涨达标】{subj} 能否高于/触及 {target}？"
    elif m_drop_below:
        subj, target = _sub_terms(m_drop_below.group(1)), _sub_terms(m_drop_below.group(2))
        zh_q = f"{prefix_tags}【下跌触发】{subj} 是否会跌破 {target}？"
    elif m_drop:
        subj, target = _sub_terms(m_drop.group(1)), _sub_terms(m_drop.group(2))
        zh_q = f"{prefix_tags}【下跌触发】{subj} 是否会跌至 {target}？"
    elif m_cont:
        subj, until = _sub_terms(m_cont.group(1)), _sub_terms(m_cont.group(2))
        zh_q = f"{prefix_tags}【持续性预测】{subj} 能否延续至 {until}？"
    elif m_passive:
        subj = _sub_terms(m_passive.group(1))
        passive_map = {
            "approved": "获批",
            "rejected": "被否决",
            "passed": "获得通过",
            "signed": "获签署",
            "banned": "被禁止",
            "impeached": "遭到弹劾",
            "indicted": "被起诉",
            "arrested": "被逮捕",
            "convicted": "被定罪",
            "fired": "被解雇",
            "removed": "被免职",
            "replaced": "被撤换",
            "elected": "当选",
            "nominated": "获得提名",
            "re-elected": "获得连任",
            "released": "发布/获释",
            "launched": "上线发布",
            "delayed": "被推迟",
            "canceled": "被取消",
            "cancelled": "被取消",
            "postponed": "被延期",
            "extended": "获延期",
            "reached": "达成",
            "lifted": "被解除",
            "repealed": "被废除",
            "acquired": "被收购",
            "merged": "完成合并",
            "listed": "上市",
            "delisted": "退市",
        }
        p_zh = passive_map.get(m_passive.group(2).lower(), m_passive.group(2))
        tail_zh = _sub_terms(m_passive.group(3)).strip()
        tail_part = f" {tail_zh}" if tail_zh else ""
        zh_q = f"{prefix_tags}【事件预测】{subj} 是否会{p_zh}{tail_part}？"
    elif m_will:
        subj = _sub_terms(m_will.group(1))
        verb_map = {
            "be": "是否会达到/成为",
            "become": "是否会成为",
            "stay": "是否会继续担任/维持",
            "remain": "是否会继续维持",
            "cut": "是否会下调",
            "raise": "是否会上调",
            "approve": "是否会批准",
            "launch": "是否会发布",
            "announce": "是否会宣布",
            "sign": "是否会签署",
            "pass": "是否会通过",
            "happen": "是否会发生",
            "occur": "是否会发生",
            "release": "是否会发布",
            "strike": "是否会发动打击",
            "invade": "是否会发动军事行动",
            "resign": "是否会辞职",
            "leave": "是否会离任",
        }
        verb_zh = verb_map.get(m_will.group(2).lower(), "是否会")
        rest = _sub_terms(m_will.group(3))
        zh_q = f"{prefix_tags}【事件预测】{subj} {verb_zh} {rest}？"
    else:
        zh_q = f"{prefix_tags}【预测合约】{_sub_terms(q_body)}"

    zh_q = _tidy_zh_question(zh_q)
    time_txt = f"预计 {end_d} 结算（约 {days:.0f} 天后）" if end_d else f"距结算约 {days:.0f} 天"
    if days > 180:
        time_txt += " · 远期长锁仓盘"
    elif days <= 14:
        time_txt += " · 近期高波动事件"
    summary_zh = f"{time_txt} · 买「是」表示事件成立（{m_yes*100:.1f}¢/份），买「否」表示事件不成立（{(1-m_yes)*100:.1f}¢/份）"
    return zh_q, summary_zh


def refresh_scan_rows_zh(scan_doc: dict[str, Any] | None) -> dict[str, Any] | None:
    """读取历史扫描缓存时，对仍含大段英文单词的 question_zh 自动使用最新词典重译。"""
    if not isinstance(scan_doc, dict):
        return scan_doc
    rows = scan_doc.get("rows")
    if not isinstance(rows, list):
        return scan_doc
    for r in rows:
        if not isinstance(r, dict):
            continue
        cur_zh = str(r.get("question_zh") or "")
        old_summary = str(r.get("summary_zh") or "")
        legacy = "买 YES=" in old_summary
        if not cur_zh or legacy or re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{2,}", cur_zh):
            new_zh, new_sum = translate_market_question_zh(r)
            if new_zh and (not cur_zh or cur_zh.startswith("【") or re.search(r"[A-Za-z]{3,}\s+[A-Za-z]{2,}", cur_zh)):
                r["question_zh"] = new_zh
            if new_sum and (not old_summary or legacy or re.search(r"[A-Za-z]{4,}\s+[A-Za-z]{4,}", old_summary)):
                r["summary_zh"] = new_sum
    return scan_doc


def binary_fractional_kelly(
    *,
    calibrated_prob: float,
    market_price: float,
    kelly_fraction: float = 0.25,
    max_event_cap: float = 0.05,
) -> float:
    """风险对称二元分数凯利：引入高价区赔率不对称阻尼，防止 1/(1-m) 在高概率区引发仓位杠杆爆炸。"""
    p = max(0.01, min(0.99, float(calibrated_prob)))
    m = max(0.01, min(0.98, float(market_price)))
    if p <= m or m >= 0.99:
        return 0.0
    full_kelly = (p - m) / (1.0 - m)
    # 赔率对称风险阻尼：m <= 0.65 不衰减；m > 0.65 随 (1-m)/0.35 平滑收缩，根治“赢小钱、输大钱”
    odds_damp = 1.0 if m <= 0.65 else ((1.0 - m) / 0.35) ** 0.75
    k_eff = max(0.01, min(1.0, float(kelly_fraction)))
    scaled = max(0.0, min(float(max_event_cap), full_kelly * k_eff * odds_damp))
    return round(scaled, 4)


def _deterministic_blind_prior(market: dict[str, Any]) -> tuple[float, str]:
    """$0 盲测先验估计：区分多候选人互斥盘与二元单事件，彻底消除冷门候选人假 Edge。"""
    q = str(market.get("question") or "").lower()
    days = float(market.get("days_to_expiry") or 30.0)
    is_multi = bool(market.get("is_multi_outcome"))
    sib_cnt = max(1, int(market.get("sibling_count") or 1))
    m_yes = float(market.get("market_prob_yes") or 0.5)

    if is_multi and sib_cnt >= 3:
        # 多候选人互斥市场（如大选/冠军）：合理无信息先验应为 1/N，绝不能盲给 46% 制造假买多信号
        base = max(0.04, min(0.45, 1.0 / min(16, sib_cnt)))
        if m_yes < 0.15:
            base = min(base, m_yes * 1.05)
        note = f"多候选互斥基准率 (1/{sib_cnt})，防止冷门选项高估"
    else:
        base = 0.42
        note = "中性基准先验(均值回归+到期惩罚)"
        if any(k in q for k in ("cut", "lower", "rate", "fed", "fomc", "recession", "war", "default")):
            base = 0.34 if days <= 45 else 0.41
            note = "宏观政策/尾部事件保守先验(防止市场短期情绪高估)"
        elif any(k in q for k in ("etf", "approve", "ipo", "launch", "hit", "above", "reach", "all time high")):
            base = 0.36 if days <= 30 else 0.44
            note = "单边里程碑事件基准率先验(考虑时间衰减)"
        elif any(k in q for k in ("win", "election", "nominee", "champion")):
            base = 0.45 if m_yes >= 0.25 else max(0.06, m_yes * 1.08)
            note = "竞猜竞争基准率先验"

    liq = float(market.get("liquidity_usd") or 0.0)
    if liq < 10_000.0:
        base = 0.65 * base + 0.35 * m_yes
    return round(max(0.04, min(0.95, base)), 4), note


def _llm_superforecast_blind(
    market: dict[str, Any],
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any] | None:
    """三阶段盲测 LLM 超级预测：隐去市场报价 m，输出精准中文翻译 + 正反证据 + 独立校准概率。"""
    try:
        from quant_system.llm.provider_gateway import call_chat_completion, resolve_llm_runtime

        rt = load_runtime_config(runtime_config_path)
        if not rt.llm_enabled:
            return None
        resolved = resolve_llm_runtime(cfg=rt, secrets_path=secrets_path)
        if not resolved.get("ready"):
            return None

        prompt = (
            "你是 Philip Tetlock 体系的超级预测员（Superforecaster）。你现在处于【盲测模式】，"
            "我刻意隐藏了 Polymarket 当前赔率，请仅凭事实基准率、事件结算规则与时间约束独立给出严谨概率，并把英文题译为通俗中文。\n"
            f"事件问题：{market.get('question')}\n"
            f"所属分类：{market.get('category')} | 距结算剩余天数：{market.get('days_to_expiry')} 天\n"
            f"结算规则摘要：{str(market.get('description') or '')[:320]}\n"
            "请严格只输出一行 JSON：\n"
            '{"question_zh": "<=30字通俗中文事件标题", "summary_zh": "<=40字白话说明该事件赌的是什么", '
            '"blind_prior": 0.05..0.95, "pro_case": "<=25字YES硬证据", "con_case": "<=25字NO反方证据", '
            '"calibrated_prob_yes": 0.05..0.95, "confidence": "HIGH|MEDIUM|LOW"}'
        )
        res = call_chat_completion(
            messages=[{"role": "user", "content": prompt}],
            cfg=rt,
            secrets_path=secrets_path,
            max_tokens=480,
            temperature=0.1,
        )
        txt = str(res.get("content") or "").strip()
        if "{" in txt and "}" in txt:
            txt = txt[txt.find("{") : txt.rfind("}") + 1]
        data = json.loads(txt)
        if not isinstance(data, dict):
            return None
        p_cal = float(data.get("calibrated_prob_yes", 0.5))
        p_prior = float(data.get("blind_prior", p_cal))
        return {
            "question_zh": str(data.get("question_zh") or "")[:80],
            "summary_zh": str(data.get("summary_zh") or "")[:100],
            "blind_prior": round(max(0.03, min(0.97, p_prior)), 4),
            "calibrated_prob_yes": round(max(0.03, min(0.97, p_cal)), 4),
            "pro_case": str(data.get("pro_case") or "")[:60],
            "con_case": str(data.get("con_case") or "")[:60],
            "confidence": str(data.get("confidence") or "MEDIUM").upper(),
            "source": "LLM_BLIND_DEBATE",
        }
    except Exception:  # noqa: BLE001
        return None


def audit_market_clause_with_llm(
    market: dict[str, Any],
    *,
    use_llm: bool = False,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any]:
    """合约条款与预言机规则风险审核器（LLM 仅审自然语言条款歧义与争议隐患，严禁干预方向概率）。"""
    from quant_system.prediction.risk_gates import audit_rule_and_oracle_risk

    base = audit_rule_and_oracle_risk(market)
    base_tier = str(base.get("tier") or "LOW").strip().upper()
    base_reasons = list(base.get("reasons") or [])
    result: dict[str, Any] = {
        **base,
        "risk_tier": base_tier,
        "ambiguity_flags": list(base_reasons),
        "audit_source": "DETERMINISTIC_RULES",
        "llm_note": "",
    }
    if not use_llm:
        return result
    try:
        from quant_system.llm.provider_gateway import call_chat_completion, resolve_llm_runtime

        rt = load_runtime_config(runtime_config_path)
        if not rt.llm_enabled:
            return result
        resolved = resolve_llm_runtime(cfg=rt, secrets_path=secrets_path)
        if not resolved.get("ready"):
            return result

        prompt = (
            "你是预测市场合规与预言机条款风控官。请只审查下方事件合约条款是否存在"
            "【主观裁决措辞、单一新闻媒体依赖、未明确截止时间戳、盘前/盘中口径混淆或社区争议】风险。\n"
            "严禁预测涨跌或输出任何赔率数字！\n"
            f"问题：{str(market.get('question') or '')[:200]}\n"
            f"预言机来源：{str(market.get('resolutionSource') or market.get('resolution_source') or '')[:120]}\n"
            f"规则描述：{str(market.get('description') or market.get('rules') or '')[:500]}\n"
            "严格只输出一行 JSON：\n"
            '{"clause_risk": "LOW|MEDIUM|HIGH", "ambiguity_flags": ["短标签"], "note": "<=40字风险说明"}'
        )
        res = call_chat_completion(
            messages=[{"role": "user", "content": prompt}],
            cfg=rt,
            secrets_path=secrets_path,
            max_tokens=220,
            temperature=0.05,
        )
        txt = str(res.get("content") or "").strip()
        if "{" in txt and "}" in txt:
            txt = txt[txt.find("{") : txt.rfind("}") + 1]
        data = json.loads(txt)
        if isinstance(data, dict):
            llm_tier = str(data.get("clause_risk") or "LOW").strip().upper()
            tier_rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "BLOCKED": 3}
            cur_rank = tier_rank.get(str(result.get("tier") or result.get("risk_tier") or "LOW").upper(), 0)
            new_rank = tier_rank.get(llm_tier, 0)
            if new_rank > cur_rank:
                result["tier"] = llm_tier
                result["risk_tier"] = llm_tier
                if llm_tier in {"HIGH", "BLOCKED"}:
                    result["passed"] = False
                    result["dispute_haircut_prob"] = max(float(result.get("dispute_haircut_prob") or 0.0), 0.12)
            extra_flags = [str(f)[:32] for f in (data.get("ambiguity_flags") or []) if str(f).strip()]
            merged_flags = list(dict.fromkeys(list(result.get("reasons") or []) + extra_flags))
            result["reasons"] = merged_flags
            result["ambiguity_flags"] = merged_flags
            result["llm_note"] = str(data.get("note") or "")[:120]
            result["audit_source"] = "LLM_CLAUSE_AUDITOR"
    except Exception:  # noqa: BLE001
        pass
    return result


POLYMARKET_TAKER_FEE_COEFF: float = STRESS_COEFFICIENT


def compute_polymarket_taker_fee_rate(prob: float) -> float:
    """兼容旧调用，返回每份合约的模拟压力费用，单位美元。"""
    return per_share_fee(prob)


def polymarket_dynamic_taker_fee_prob(price_prob: float) -> float:
    """兼容别名，返回每份合约的模拟成本。"""
    return compute_polymarket_taker_fee_rate(price_prob)


def evaluate_three_judge_jury(
    *,
    side: str,
    calibrated_prob_side: float,
    market_prob_side: float,
    entry_prob: float,
    net_edge_pct: float,
    min_edge_pct: float,
    z_price: float,
    ret_1m_pct: float,
    ret_3m_pct: float,
    window_started: bool,
    sigma_1m_pct: float = 0.08,
    seconds_to_expiry: int = 180,
    strategy_profile: str = "sniper_85",
    symbol: str = "",
    jump_regime: str = "CALM",
    cross_breadth: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """4-Judge Jury 多法官顺势狙击评估（兼容 3-Judge 调用）：封杀逆势彩票、防插针绞肉机与山寨单飞。"""
    prof = str(strategy_profile or "sniper_85").strip().lower()
    if prof not in {"sniper_85", "balanced"}:
        prof = "sniper_85"
    is_sniper = prof == "sniper_85"

    is_yes = str(side).upper() == "YES"
    signed_z = float(z_price) if is_yes else -float(z_price)
    p_s = float(calibrated_prob_side)
    mkt_s = float(market_prob_side)
    ent_p = float(entry_prob)
    edge_v = float(net_edge_pct)
    tau = max(0, int(seconds_to_expiry or 0))
    sym_u = str(symbol or "").strip().upper()
    # 仅在剧烈插针初期且现货尚未拉开决定性优势(|z|<1.5)时触发防插针高门槛，不误杀真单边突破
    is_shock_early = bool(str(jump_regime or "").upper() == "JUMP_FAT_TAIL" and tau > 120 and signed_z < 1.50)

    # 通道 B：中后段高确定性收敛锁利 (74c-90c, p>=88%, |z|>=1.15, 剩<=180s, 扣费正优势>=0.5%)
    is_conv_track = bool(
        is_sniper
        and tau <= 180
        and p_s >= 0.88
        and signed_z >= 1.15
        and 0.74 <= ent_p <= 0.90
        and mkt_s >= 0.72
    )

    min_p_side = 0.84 if (is_sniper and is_shock_early) else (0.76 if is_sniper else 0.68)
    min_entry = 0.46 if is_sniper else 0.42
    max_entry = 0.90 if is_sniper else 0.91
    min_z = 1.10 if (is_sniper and is_shock_early) else (0.72 if is_sniper else 0.45)
    min_mkt_side = 0.45 if is_sniper else 0.40
    max_gap = 0.44 if is_sniper else 0.48
    eff_edge_req = 0.5 if is_conv_track else (min(float(min_edge_pct), 1.5) if is_sniper else min(float(min_edge_pct), 2.5))

    # Judge 1: 高确信度 + 封杀逆势彩票 + 现货安全偏离垫（插针初期自动抬升门槛）
    j1_conf = p_s >= min_p_side
    j1_band = min_entry <= ent_p <= max_entry
    j1_z = signed_z >= min_z
    j1_ok = bool(j1_conf and j1_band and j1_z)

    # Judge 2: 市场共识未逆向对抗 + 扣除动态费率后正优势
    gap = p_s - mkt_s
    j2_consensus = mkt_s >= min_mkt_side and gap <= max_gap
    j2_edge = edge_v >= eff_edge_req
    j2_ok = bool(j2_consensus and j2_edge)

    # Judge 3: 已开盘 + 波动率自适应防剧烈反向插针
    r1 = float(ret_1m_pct)
    flip_lim_pct = max(0.06, 0.9 * max(0.04, float(sigma_1m_pct or 0.08)))
    mom_ok = (r1 >= -flip_lim_pct) if is_yes else (r1 <= flip_lim_pct)
    j3_ok = bool(window_started and mom_ok)

    # Judge 4 (可选启用): 跨币种广度共振 + BTC 领航方向不背离（防止山寨单飞踩雷）
    has_breadth = isinstance(cross_breadth, dict) and int(cross_breadth.get("symbols_count") or 0) >= 2
    j4_ok = True
    j4_reason_code = ""
    if has_breadth and is_sniper:
        btc_r1 = float(cross_breadth.get("btc_ret_1m_pct") or 0.0)
        br_aligned = float(cross_breadth.get("breadth_up_ratio" if is_yes else "breadth_down_ratio") or 0.5)
        is_btc = sym_u in {"", "BTC", "BTCUSDT"}
        is_alt = sym_u not in {"", "BTC", "BTCUSDT", "ETH", "ETHUSDT"}
        # 非 BTC 币种禁止在龙头 BTC 1m 急反转时逆向追单
        if not is_btc and ((is_yes and btc_r1 <= -0.055) or ((not is_yes) and btc_r1 >= 0.055)):
            j4_ok = False
            j4_reason_code = "BTC_LEADER_CONFLICT"
        # 山寨币需满足跨币种广度共振（>=50%同向），除非自身走出极强独立行情 |z|>=1.35
        elif is_alt and br_aligned < 0.50 and signed_z < 1.35:
            j4_ok = False
            j4_reason_code = "BREADTH_DIVERGENCE"

    max_score = 4 if has_breadth else 3
    score = int(j1_ok) + int(j2_ok) + int(j3_ok) + (int(j4_ok) if has_breadth else 0)
    passed = score == max_score

    block_code = ""
    if is_conv_track and passed:
        reason_cn = f"{max_score}/{max_score} 尾盘高胜率锁利"
        reason_en = f"{max_score}/{max_score} Convergence Lock"
    else:
        reason_cn = f"{max_score}/{max_score} 黄金狙击放行" if is_sniper else f"{max_score}/{max_score} 平衡策略放行"
        reason_en = f"{max_score}/{max_score} Sniper Pass" if is_sniper else f"{max_score}/{max_score} Balanced Pass"
    if not passed:
        if not window_started:
            block_code = "NOT_STARTED"
            reason_cn = f"{score}/{max_score} 拦截 · 未开盘"
            reason_en = f"{score}/{max_score} Hold · Upcoming"
        elif not j1_band:
            block_code = "CONTRARIAN_LOTTERY" if ent_p < min_entry else "TOO_EXPENSIVE"
            reason_cn = f"{score}/{max_score} 拦截 · 禁逆势彩票" if ent_p < min_entry else f"{score}/{max_score} 拦截 · 赔率过高"
            reason_en = f"{score}/{max_score} Veto · No Contrarian" if ent_p < min_entry else f"{score}/{max_score} Veto · Price Cap"
        elif not j1_conf:
            block_code = "SHOCK_GUARD" if is_shock_early else "LOW_CONFIDENCE"
            reason_cn = f"{score}/{max_score} 拦截 · 插针防过热" if is_shock_early else f"{score}/{max_score} 拦截 · 胜率<{int(min_p_side*100)}%"
            reason_en = f"{score}/{max_score} Veto · Shock Guard" if is_shock_early else f"{score}/{max_score} Veto · Conf<{int(min_p_side*100)}%"
        elif not j1_z:
            block_code = "WEAK_SPOT_DIVERGENCE"
            reason_cn = f"{score}/{max_score} 拦截 · 现货偏离不足"
            reason_en = f"{score}/{max_score} Veto · Weak Spot Z"
        elif not j2_consensus:
            block_code = "MARKET_DISAGREEMENT"
            reason_cn = f"{score}/{max_score} 拦截 · 盘口共识背离"
            reason_en = f"{score}/{max_score} Veto · Market Conflict"
        elif not j2_edge:
            block_code = "LOW_NET_EDGE"
            reason_cn = f"{score}/{max_score} 拦截 · 扣费优势不足"
            reason_en = f"{score}/{max_score} Veto · Low Net Edge"
        elif not j3_ok:
            block_code = "MOMENTUM_DIVERGENCE"
            reason_cn = f"{score}/{max_score} 拦截 · 现货急反转"
            reason_en = f"{score}/{max_score} Veto · Sharp Reversal"
        else:
            block_code = j4_reason_code or "BREADTH_DIVERGENCE"
            if block_code == "BTC_LEADER_CONFLICT":
                reason_cn = f"{score}/{max_score} 拦截 · BTC龙头背离"
                reason_en = f"{score}/{max_score} Veto · BTC Conflict"
            else:
                reason_cn = f"{score}/{max_score} 拦截 · 跨币广度背离"
                reason_en = f"{score}/{max_score} Veto · Breadth Split"

    return {
        "profile": prof,
        "track": "CONVERGENCE_LOCK" if is_conv_track else "MOMENTUM_SNIPE",
        "passed": passed,
        "score": score,
        "max_score": max_score,
        "min_edge_required_pct": round(eff_edge_req, 2),
        "block_code": block_code,
        "summary_cn": reason_cn,
        "summary_en": reason_en,
        "j1_high_conf_trend": j1_ok,
        "j2_consensus_fee_edge": j2_ok,
        "j3_momentum_window": j3_ok,
        "j4_cross_breadth": j4_ok,
        **fee_assumption(True),
        "fee_per_share_usd": per_share_fee(ent_p),
        "dynamic_fee_pct": round(per_share_fee(ent_p) / ent_p * 100, 4) if ent_p > 0 else None,
    }


def evaluate_prediction_market(
    market: dict[str, Any],
    *,
    bankroll_usd: float = 1000.0,
    min_edge_pct: float = 6.0,
    kelly_fraction: float = 0.25,
    strategy_profile: str = "sniper_85",
    use_llm: bool = False,
    short_context_map: dict[str, dict[str, Any]] | None = None,
    clob_books: dict[str, dict[str, Any]] | None = None,
    online_kappa: float | None = None,
    online_temp: float = 1.04,
    online_pool_weight: float = 0.72,
    cross_breadth: dict[str, Any] | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对单条预测市场完成 中文语义摘要 -> 盲测先验/BSM微结构定价 -> 贝叶斯校准 -> Edge 过滤 -> 1/4 凯利定容。"""
    m_yes = float(market.get("market_prob_yes") or 0.5)
    m_no = float(market.get("market_prob_no") or (1.0 - m_yes))
    spread = float(market.get("spread_prob") or 0.015)

    # 先解析 Polymarket CLOB L2 真实盘口：一旦 CLOB L2 可用，立刻以实时盘口替代可能滞后 30s 的 Gamma 快照！
    tok_yes = str(market.get("clob_token_yes") or "").strip()
    tok_no = str(market.get("clob_token_no") or "").strip()
    cutoff = now or datetime.now(timezone.utc)
    condition = str(market.get("condition_id") or "")
    bk_yes = visible_book((clob_books or {}).get(tok_yes), tok_yes, condition, cutoff)
    bk_no = visible_book((clob_books or {}).get(tok_no), tok_no, condition, cutoff)
    probe_stake = max(10.0, min(50.0, float(bankroll_usd) * 0.03))

    bk_yes = snapshot_book(bk_yes)
    bk_no = snapshot_book(bk_no)

    book_source = "GAMMA_FALLBACK"
    ask_yes_clob = float(market.get("best_ask_yes") or min(0.99, m_yes + spread * 0.5))
    bid_yes_clob = float(market.get("best_bid_yes") or max(0.01, m_yes - spread * 0.5))
    ask_no_clob = max(0.01, min(0.99, round(1.0 - bid_yes_clob, 4)))
    bid_no_clob = max(0.01, min(0.99, round(1.0 - ask_yes_clob, 4)))
    vwap_yes = m_yes
    vwap_no = m_no
    slip_yes_bps = 0.0
    slip_no_bps = 0.0
    depth_yes_usd = float(market.get("liquidity_usd") or 0.0)
    depth_no_usd = float(market.get("liquidity_usd") or 0.0)
    bid_depth_yes_usd = depth_yes_usd
    bid_depth_no_usd = depth_no_usd
    depth_ok_yes = True
    depth_ok_no = True

    fill_yes = simulate_clob_fill(bk_yes, side="BUY", stake_usd=probe_stake) if bk_yes else {"ok": False}
    fill_no = simulate_clob_fill(bk_no, side="BUY", stake_usd=probe_stake) if bk_no else {"ok": False}

    if bk_yes is not None:
        book_source = "CLOB_L2"
        bid_yes_clob = float(bk_yes.get("best_bid") or 0.0)
        ask_yes_clob = float(bk_yes.get("best_ask") or 1.0)
        bid_depth_yes_usd = float(bk_yes.get("bid_depth_usd") or 0.0)
        if fill_yes.get("ok"):
            vwap_yes = float(fill_yes["vwap_price"])
            slip_yes_bps = float(fill_yes["slippage_bps"])
            depth_yes_usd = float(fill_yes["depth_usd"])
            depth_ok_yes = bool(fill_yes["depth_ok"] and slip_yes_bps <= 250.0 and 0.06 <= vwap_yes <= 0.94)
        else:
            vwap_yes = min(0.99, ask_yes_clob)
            depth_yes_usd = 0.0
            depth_ok_yes = False
        # 实时用 CLOB 中间价更新 m_yes（严禁再用滞后 Gamma 50% 污染贝叶斯锚定）
        if bid_yes_clob > 0.0 and ask_yes_clob < 1.0:
            m_yes = round((bid_yes_clob + ask_yes_clob) / 2.0, 4)
            spread = max(0.002, round(ask_yes_clob - bid_yes_clob, 4))
        elif ask_yes_clob < 1.0:
            m_yes = round(ask_yes_clob, 4)
            spread = 0.04
        elif bid_yes_clob > 0.0:
            m_yes = round(bid_yes_clob, 4)
            spread = 0.04
        m_no = round(max(0.01, min(0.99, 1.0 - m_yes)), 4)

    if bk_no is not None:
        book_source = "CLOB_L2"
        bid_no_clob = float(bk_no.get("best_bid") or 0.0)
        ask_no_clob = float(bk_no.get("best_ask") or 1.0)
        bid_depth_no_usd = float(bk_no.get("bid_depth_usd") or 0.0)
        if fill_no.get("ok"):
            vwap_no = float(fill_no["vwap_price"])
            slip_no_bps = float(fill_no["slippage_bps"])
            depth_no_usd = float(fill_no["depth_usd"])
            depth_ok_no = bool(fill_no["depth_ok"] and slip_no_bps <= 250.0 and 0.06 <= vwap_no <= 0.94)
        else:
            vwap_no = min(0.99, ask_no_clob)
            depth_no_usd = 0.0
            depth_ok_no = False
        if bid_no_clob > 0.0 and ask_no_clob < 1.0:
            m_no = round((bid_no_clob + ask_no_clob) / 2.0, 4)
            if bk_yes is None:
                spread = max(0.002, round(ask_no_clob - bid_no_clob, 4))
        elif ask_no_clob < 1.0:
            m_no = round(ask_no_clob, 4)
        elif bid_no_clob > 0.0:
            m_no = round(bid_no_clob, 4)
        if bk_yes is None:
            m_yes = round(max(0.01, min(0.99, 1.0 - m_no)), 4)
            depth_ok_yes = False
    elif bk_yes is not None:
        depth_ok_no = False

    fallback_q_zh, fallback_sum_zh = translate_market_question_zh({**market, "market_prob_yes": m_yes})

    extra_quant: dict[str, Any] = {}
    short_priced = None
    if market.get("is_crypto_short") and short_context_map:
        from quant_system.prediction.crypto_short_pricer import price_crypto_short_market

        btc_z_lead = float((cross_breadth or {}).get("btc_z_1m") or 0.0)
        short_priced = price_crypto_short_market(
            market,
            context_map=short_context_map,
            now=cutoff,
            btc_lead_z=btc_z_lead,
        )

    # LLM 仅承担自然语言条款与预言机歧义审核，方向性概率彻底收归数学定价与客观贝叶斯先验
    clause_audit = audit_market_clause_with_llm(
        market,
        use_llm=bool(use_llm and short_priced is None),
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
    )
    offline_no_llm = False
    if short_priced is not None:
        from quant_system.prediction.crypto_short_pricer import apply_online_bayesian_calibration

        blind_p0 = float(short_priced["prob_up"])
        # 在线一维 Log-Odds 贝叶斯校准（唯一标量 kappa 收缩相对市场中位价的超额对数几率）
        calibrated_yes = apply_online_bayesian_calibration(
            blind_p0,
            m_yes,
            kappa=online_kappa,
            temperature=online_temp,
            pool_weight=online_pool_weight,
        )
        eff_kappa = (
            round(max(0.35, min(0.95, float(online_kappa))), 2)
            if online_kappa is not None
            else round(max(0.35, min(0.95, float(online_pool_weight) / max(0.5, float(online_temp)))), 2)
        )
        pro_case = str(short_priced["pro_case"])
        con_case = f"盘口隐含看涨 {m_yes*100:.1f}% · 价差摩擦 {spread*100:.1f}% · 校准权重 κ={eff_kappa:.2f}"
        question_zh = fallback_q_zh
        sp_px = float(short_priced["spot_price"])
        op_px = float(short_priced["window_open_price"])
        d_pct = float(short_priced["delta_pct"])
        sec_r = int(short_priced["seconds_to_expiry"])
        mm, ss = divmod(max(0, sec_r), 60)
        win_lbl = "进行中" if short_priced.get("window_started") else "下期预开"
        px_fmt = ",.4f" if sp_px < 10.0 else ",.2f"
        summary_zh = (
            f"{win_lbl} 剩 {mm:02d}:{ss:02d} · 现价 ${format(sp_px, px_fmt)} vs 开盘 ${format(op_px, px_fmt)} ({d_pct:+.3f}%) · "
            f"1m波动 {short_priced['sigma_1m_pct']:.2f}%"
        )
        model_src = "STUDENT_T_JUMP_2.0"
        extra_quant = {
            "model_version": "3.1",
            "spot_price": sp_px,
            "window_open_price": op_px,
            "delta_pct": d_pct,
            "seconds_to_expiry": sec_r,
            "window_started": bool(short_priced.get("window_started")),
            "sigma_1m_pct": float(short_priced["sigma_1m_pct"]),
            "ws_active": bool(short_priced.get("ws_active")),
            "nu_df": float(short_priced.get("nu_df") or 6.0),
            "jump_regime": str(short_priced.get("jump_regime") or "CALM"),
            "bsm_gaussian_prob_up": float(short_priced.get("bsm_gaussian_prob_up") or blind_p0),
            "tail_dampening_pct": float(short_priced.get("tail_dampening_pct") or 0.0),
            "max_jump_sigma": float(short_priced.get("max_jump_sigma") or 0.0),
            "z_price": float(short_priced.get("z_price") or 0.0),
            "ret_1m_pct": float(short_priced.get("ret_1m_pct") or 0.0),
            "ret_3m_pct": float(short_priced.get("ret_3m_pct") or 0.0),
            "price_source": short_priced["price_source"],
            "price_verified": short_priced["price_verified"],
            "price_received_ms": short_priced["price_received_ms"],
            "price_close_ms": short_priced["price_close_ms"],
            "calibration_kappa": eff_kappa,
            "calibration_temp": round(float(online_temp), 2),
            "calibration_pool_weight": round(float(online_pool_weight), 2),
            "cross_breadth": cross_breadth or {},
        }
    else:
        question_zh = fallback_q_zh
        summary_zh = fallback_sum_zh
        llm_res = (
            _llm_superforecast_blind(
                market,
                runtime_config_path=runtime_config_path,
                secrets_path=secrets_path,
            )
            if use_llm
            else None
        )
        if isinstance(llm_res, dict) and llm_res.get("calibrated_prob_yes") is not None:
            blind_p0 = round(max(0.02, min(0.98, float(llm_res["calibrated_prob_yes"]))), 4)
            is_multi = bool(market.get("is_multi_outcome"))
            w_prior = 0.25 if is_multi else 0.45
            calibrated_yes = round(max(0.02, min(0.98, w_prior * blind_p0 + (1.0 - w_prior) * m_yes)), 4)
            question_zh = str(llm_res.get("question_zh") or fallback_q_zh)
            summary_zh = str(llm_res.get("summary_zh") or fallback_sum_zh)
            pro_case = str(llm_res.get("pro_case") or "LLM 盲测正方证据")
            con_case = str(llm_res.get("con_case") or f"市场隐含概率 {m_yes*100:.1f}% · 价差摩擦 {spread*100:.1f}%")
            model_src = "LLM_BLIND_DEBATE"
        else:
            # 离线无 LLM 时严禁用硬编码关键词先验以 45% 权重强行拉偏市场价：严格锚定市场隐含概率，零 Edge、不可执行
            offline_no_llm = True
            blind_p0 = round(max(0.01, min(0.99, m_yes)), 4)
            calibrated_yes = blind_p0
            pro_case = "离线无 LLM：锚定市场隐含概率基线（零主观偏置）"
            con_case = f"市场隐含概率 {m_yes*100:.1f}% · 价差摩擦 {spread*100:.1f}%（离线仅观察）"
            model_src = "MARKET_BASELINE_NO_LLM"

    calibrated_no = round(1.0 - calibrated_yes, 4)

    is_short_mk = bool(market.get("is_crypto_short") and short_priced is not None)
    fee_yes = compute_polymarket_taker_fee_rate(vwap_yes if book_source == "CLOB_L2" else m_yes) if is_short_mk else 0.0
    fee_no = compute_polymarket_taker_fee_rate(vwap_no if book_source == "CLOB_L2" else m_no) if is_short_mk else 0.0

    if book_source == "CLOB_L2":
        # 按模拟成交均价与单份压力费用扣减预期优势。
        edge_yes_pct = (calibrated_yes - vwap_yes - fee_yes) * 100.0 if depth_ok_yes else -99.0
        edge_no_pct = (calibrated_no - vwap_no - fee_no) * 100.0 if depth_ok_no else -99.0
    else:
        edge_yes_pct = (calibrated_yes - m_yes - spread * 0.5 - fee_yes) * 100.0
        edge_no_pct = (calibrated_no - m_no - spread * 0.5 - fee_no) * 100.0

    if edge_yes_pct >= edge_no_pct and edge_yes_pct >= float(min_edge_pct):
        action = "BET_YES"
        chosen_edge_pct = round(edge_yes_pct, 2)
        entry_prob = vwap_yes if book_source == "CLOB_L2" else m_yes
        kelly_w = binary_fractional_kelly(
            calibrated_prob=calibrated_yes,
            market_price=min(0.98, entry_prob + fee_yes),
            kelly_fraction=kelly_fraction,
        )
        chosen_slip_bps = slip_yes_bps
        chosen_depth_usd = depth_yes_usd
        chosen_depth_ok = depth_ok_yes
    elif edge_no_pct > edge_yes_pct and edge_no_pct >= float(min_edge_pct):
        action = "BET_NO"
        chosen_edge_pct = round(edge_no_pct, 2)
        entry_prob = vwap_no if book_source == "CLOB_L2" else m_no
        kelly_w = binary_fractional_kelly(
            calibrated_prob=calibrated_no,
            market_price=min(0.98, entry_prob + fee_no),
            kelly_fraction=kelly_fraction,
        )
        chosen_slip_bps = slip_no_bps
        chosen_depth_usd = depth_no_usd
        chosen_depth_ok = depth_ok_no
    else:
        action = "PASS"
        raw_best = max(
            (calibrated_yes - (vwap_yes if book_source == "CLOB_L2" else m_yes) - fee_yes) * 100.0,
            (calibrated_no - (vwap_no if book_source == "CLOB_L2" else m_no) - fee_no) * 100.0,
        )
        chosen_edge_pct = round(raw_best, 2)
        kelly_w = 0.0
        entry_prob = vwap_yes if book_source == "CLOB_L2" else m_yes
        chosen_slip_bps = min(slip_yes_bps, slip_no_bps) if (slip_yes_bps > 0 and slip_no_bps > 0) else max(slip_yes_bps, slip_no_bps)
        chosen_depth_usd = max(depth_yes_usd, depth_no_usd)
        chosen_depth_ok = bool(depth_ok_yes or depth_ok_no)

    jury_verdict: dict[str, Any] | None = None
    if is_short_mk:
        eval_side = "YES" if (action == "BET_YES" or (action == "PASS" and calibrated_yes >= 0.5)) else "NO"
        eval_cal = calibrated_yes if eval_side == "YES" else calibrated_no
        eval_mkt = m_yes if eval_side == "YES" else m_no
        eval_entry = (
            (vwap_yes if book_source == "CLOB_L2" else m_yes)
            if eval_side == "YES"
            else (vwap_no if book_source == "CLOB_L2" else m_no)
        )
        eval_fee = fee_yes if eval_side == "YES" else fee_no
        eval_edge = edge_yes_pct if eval_side == "YES" else edge_no_pct
        jury_verdict = evaluate_three_judge_jury(
            side=eval_side,
            calibrated_prob_side=eval_cal,
            market_prob_side=eval_mkt,
            entry_prob=eval_entry,
            net_edge_pct=eval_edge,
            min_edge_pct=float(min_edge_pct),
            z_price=float(extra_quant.get("z_price") or 0.0),
            ret_1m_pct=float(extra_quant.get("ret_1m_pct") or 0.0),
            ret_3m_pct=float(extra_quant.get("ret_3m_pct") or 0.0),
            window_started=bool(extra_quant.get("window_started", True)),
            sigma_1m_pct=float(extra_quant.get("sigma_1m_pct") or 0.08),
            seconds_to_expiry=int(extra_quant.get("seconds_to_expiry", 0)),
            strategy_profile=strategy_profile,
            symbol=str(market.get("underlying_symbol") or ""),
            jump_regime=str(extra_quant.get("jump_regime") or "CALM"),
            cross_breadth=cross_breadth,
        )
        if jury_verdict["passed"] and action == "PASS":
            # 3-Judge 黄金双通道（1.5% 顺势狙击 / 0.5% 尾盘高确定性锁利）全部通过时，升级为可执行信号
            action = "BET_YES" if eval_side == "YES" else "BET_NO"
            chosen_edge_pct = round(eval_edge, 2)
            entry_prob = eval_entry
            kelly_w = binary_fractional_kelly(
                calibrated_prob=eval_cal,
                market_price=min(0.98, entry_prob + eval_fee),
                kelly_fraction=kelly_fraction,
            )
            chosen_slip_bps = slip_yes_bps if eval_side == "YES" else slip_no_bps
            chosen_depth_usd = depth_yes_usd if eval_side == "YES" else depth_no_usd
            chosen_depth_ok = depth_ok_yes if eval_side == "YES" else depth_ok_no
        elif action in {"BET_YES", "BET_NO"} and not jury_verdict["passed"]:
            action = "PASS"
            kelly_w = 0.0

    # 条款与预言机硬拦截：存在 HIGH/BLOCKED 争议风险或模糊裁决表述时强制禁止下单
    audit_tier = str(clause_audit.get("tier") or clause_audit.get("risk_tier") or "LOW").upper()
    if (not bool(clause_audit.get("passed", True))) or audit_tier in {"HIGH", "BLOCKED"}:
        action = "PASS"
        kelly_w = 0.0
        flags_s = ",".join(str(x) for x in (clause_audit.get("reasons") or clause_audit.get("ambiguity_flags") or [])[:3])
        con_case = f"[条款风控拦截 {audit_tier}] {flags_s or '预言机裁决风险'}"

    if offline_no_llm:
        action = "PASS"
        chosen_edge_pct = 0.0
        kelly_w = 0.0

    chosen_book = {"BET_YES": bk_yes, "BET_NO": bk_no}.get(action)
    if (market.get("is_crypto_short") and short_priced is None
            or tok_yes and tok_yes == tok_no
            or book_source == "CLOB_L2" and (not chosen_book or not chosen_depth_ok)):
        action = "PASS"
        kelly_w = 0.0
        chosen_book = None
    suggested_stake_usd = round(max(0.0, float(bankroll_usd)) * kelly_w, 2)
    return {
        **market,
        **extra_quant,
        "market_prob_yes": round(m_yes, 4),
        "market_prob_no": round(m_no, 4),
        "spread_prob": round(spread, 4),
        "question_zh": question_zh,
        "summary_zh": summary_zh,
        "blind_prior_yes": blind_p0,
        "raw_model_prob_yes": round(blind_p0, 4),
        "raw_model_prob_no": round(1.0 - blind_p0, 4),
        "calibrated_prob_yes": calibrated_yes,
        "calibrated_prob_no": calibrated_no,
        "edge": round(chosen_edge_pct / 100.0, 6),
        "net_edge_pct": chosen_edge_pct,
        "action": action,
        "actionable": bool(action != "PASS"),
        "entry_price_prob": round(entry_prob, 4),
        **fee_assumption(is_short_mk),
        "kelly_weight_pct": round(kelly_w * 100.0, 2),
        "suggested_stake_usd": suggested_stake_usd,
        "book_source": book_source,
        **book_evidence(chosen_book if chosen_depth_ok and tok_yes != tok_no else None),
        "clob_book_yes": bk_yes,
        "clob_book_no": bk_no,
        "decision_ts": cutoff.timestamp(),
        "clob_best_ask_yes": ask_yes_clob if bk_yes else None,
        "clob_best_bid_yes": bid_yes_clob if bk_yes else None,
        "clob_best_ask_no": ask_no_clob if bk_no else None,
        "clob_best_bid_no": bid_no_clob if bk_no else None,
        "clob_bid_depth_yes_usd": bid_depth_yes_usd if bk_yes else None,
        "clob_bid_depth_no_usd": bid_depth_no_usd if bk_no else None,
        "entry_slippage_bps": round(chosen_slip_bps, 1),
        "clob_depth_usd": round(chosen_depth_usd, 2),
        "clob_depth_ok": bool(chosen_depth_ok),
        "jury_verdict": jury_verdict,
        "pro_case": pro_case,
        "con_case": con_case,
        "rule_risk_tier": str(clause_audit.get("tier") or clause_audit.get("risk_tier") or "LOW"),
        "clause_audit": clause_audit,
        "model_source": model_src,
    }


def scan_prediction_opportunities(
    *,
    limit: int = 24,
    use_llm: bool = False,
    horizon: str = "near_60d",  # "crypto_5m15m" | "binance" | "near_60d" | "all"
    query: str = "",
    fetch_clob_depth: bool = True,
    save_path: Path | None = PREDICTION_SCAN_PATH,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    client: PolymarketClient | None = None,
    binance_client: Any = None,
    kline_transport: Any = None,
    ledger_path: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """全自动扫描预测市场（支持 5m/15m 加密涨跌、币安官方预测、近期活跃与海量全市场检索 + 自动到期结算）。"""
    from quant_system.prediction.binance_prediction_client import BinancePredictionClient
    from quant_system.prediction.calibration_engine import fit_online_temperature_and_pooling
    from quant_system.prediction.crypto_short_pricer import (
        auto_settle_expired_crypto_bets,
        compute_cross_asset_breadth,
        fetch_crypto_short_context_batch,
    )
    from quant_system.prediction.prediction_ledger import PredictionPaperLedger

    ref_now = now or datetime.now(timezone.utc)
    rt_cfg = load_runtime_config(runtime_config_path)
    pclient = client or PolymarketClient.from_runtime(
        secrets_path=secrets_path,
        timeout=float(rt_cfg.api_timeout_seconds),
    )

    # 先自动核查并结算已到期的 5m / 15m 加密涨跌模拟盘持仓，并拟合在线一维校准权重 kappa
    auto_settled: list[dict[str, Any]] = []
    online_cal: dict[str, Any] = {"kappa": 0.70, "temperature": 1.07, "pool_weight": 0.75, "fitted": False}
    try:
        ledger_obj = PredictionPaperLedger(
            ledger_path=ledger_path,
            initial_capital=rt_cfg.prediction_paper_capital_usd,
        )
        auto_settled = auto_settle_expired_crypto_bets(
            ledger_obj,
            now=ref_now,
            transport=kline_transport,
            client=pclient,
        )
        online_cal = fit_online_temperature_and_pooling(
            ledger_obj.state, as_of_utc=ref_now,
            strategy_pillar="LEGACY_5M" if horizon == "crypto_5m15m" else None,
        )
    except Exception:  # noqa: BLE001
        auto_settled = []

    norm_horizon = str(horizon or "near_60d").strip().lower()
    if norm_horizon not in {"crypto_5m15m", "binance", "near_60d", "all"}:
        norm_horizon = "near_60d"
    clean_q = str(query or "").strip()
    eff_limit = max(4, min(60, int(limit)))

    binance_status: dict[str, Any] | None = None
    raw_markets: list[dict[str, Any]] = []

    if norm_horizon == "crypto_5m15m":
        raw_markets = pclient.fetch_crypto_updown_markets(
            coins=("btc", "eth", "sol", "xrp"),
            intervals=(300, 900),
            include_next=True,
            query=clean_q,
            now=now,
        )
    elif norm_horizon == "binance":
        bclient = binance_client or BinancePredictionClient.from_runtime(
            secrets_path=secrets_path,
            timeout=float(rt_cfg.api_timeout_seconds),
        )
        bn_res = bclient.fetch_markets(query=clean_q, limit=eff_limit, now=ref_now)
        binance_status = {
            "ok": bool(bn_res.get("ok")),
            "status": str(bn_res.get("status") or ""),
            "message": str(bn_res.get("message") or ""),
        }
        raw_markets = list(bn_res.get("markets") or [])
        # 若币安官方 Web3 Prediction 尚未开通/未返盘口，自动融合展示免密钥实时 5m/15m 加密涨跌盘，绝不空白
        if not raw_markets:
            raw_markets = pclient.fetch_crypto_updown_markets(
                coins=("btc", "eth", "sol", "xrp"),
                intervals=(300, 900),
                include_next=True,
                query=clean_q,
                now=now,
            )
    else:
        max_days = None if norm_horizon == "all" else 60.0
        raw_markets = pclient.fetch_active_markets(
            limit=eff_limit,
            max_days_to_expiry=max_days,
            max_per_event=2,
            query=clean_q,
            now=ref_now,
        )
        # 在「全部市场」或关键词包含 btc/eth/sol/5m/15m 时自动置顶补充当期 5m/15m 加密涨跌盘
        if norm_horizon == "all" or any(k in clean_q.lower() for k in ("btc", "bitcoin", "eth", "sol", "5m", "15m", "up", "涨")):
            short_extra = pclient.fetch_crypto_updown_markets(
                coins=("btc", "eth", "sol", "xrp"),
                intervals=(300, 900),
                include_next=False,
                query=clean_q,
                now=now,
            )
            existing_ids = {str(m.get("market_id")) for m in raw_markets}
            raw_markets = [m for m in short_extra if str(m.get("market_id")) not in existing_ids] + raw_markets

    # 对包含 5m/15m 加密涨跌盘的批次，一次性并发抓取币安 1m K 线与 1s WS 上下文
    short_syms = sorted({
        str(m.get("underlying_symbol") or "").upper()
        for m in raw_markets
        if m.get("is_crypto_short") and m.get("underlying_symbol")
    })
    short_ctx_map = (
        fetch_crypto_short_context_batch(short_syms, timeout=min(6.0, float(rt_cfg.api_timeout_seconds)),
                                         transport=kline_transport, now=now)
        if short_syms
        else {}
    )

    # 并发轻量拉取重点活跃合约（进行中 5m/15m 盘 + Top 宏观盘）的 Polymarket CLOB L2 真实盘口
    clob_books: dict[str, dict[str, Any]] = {}
    if fetch_clob_depth:
        clob_tokens: list[str] = []
        target_slice = raw_markets[:eff_limit]
        short_checked = 0
        macro_checked = 0
        for mk in target_slice:
            if mk.get("venue") not in {None, "", "polymarket"}:
                continue
            ty = str(mk.get("clob_token_yes") or "").strip()
            tn = str(mk.get("clob_token_no") or "").strip()
            if mk.get("is_crypto_short"):
                if short_checked < 12:
                    if ty:
                        clob_tokens.append(ty)
                    if tn:
                        clob_tokens.append(tn)
                    short_checked += 1
            elif macro_checked < 6:
                if ty:
                    clob_tokens.append(ty)
                macro_checked += 1
        if clob_tokens:
            try:
                clob_books = pclient.fetch_clob_books_batch(clob_tokens, max_workers=6, per_req_timeout=2.5)
            except Exception:  # noqa: BLE001
                clob_books = {}

    # 5m/15m 超短盘点差小、周期短，自动采用更灵敏的 3.5% Edge 门槛（若用户设得更低则取用户值）
    eff_min_edge = (
        min(float(rt_cfg.prediction_min_edge_pct), 3.5)
        if norm_horizon == "crypto_5m15m"
        else float(rt_cfg.prediction_min_edge_pct)
    )

    if now is None:
        ref_now = datetime.now(timezone.utc)
    cross_breadth = compute_cross_asset_breadth(short_ctx_map, now=ref_now) if short_ctx_map else None
    scored: list[dict[str, Any]] = []
    for idx, mk in enumerate(raw_markets[:eff_limit]):
        allow_llm = bool(use_llm and idx < 5 and not mk.get("is_crypto_short"))
        mk_edge_th = min(eff_min_edge, 3.5) if mk.get("is_crypto_short") else float(rt_cfg.prediction_min_edge_pct)
        scored.append(
            evaluate_prediction_market(
                mk,
                bankroll_usd=rt_cfg.prediction_paper_capital_usd,
                min_edge_pct=mk_edge_th,
                kelly_fraction=rt_cfg.prediction_kelly_fraction,
                strategy_profile=getattr(rt_cfg, "prediction_strategy_profile", "sniper_85"),
                use_llm=allow_llm,
                short_context_map=short_ctx_map,
                clob_books=clob_books,
                online_kappa=online_cal.get("kappa"),
                online_temp=float(online_cal.get("temperature") or 1.04),
                online_pool_weight=float(online_cal.get("pool_weight") or 0.75),
                cross_breadth=cross_breadth,
                runtime_config_path=runtime_config_path,
                secrets_path=secrets_path,
                now=ref_now,
            )
        )

    # 展示价不能解除熔断。只有同仓位、整笔可兑现的报价能刷新模拟净值。
    try:
        from quant_system.prediction.auto_runner import _exit_fill, _liquidation_mark

        ledger_obj = PredictionPaperLedger(ledger_path=ledger_path, initial_capital=rt_cfg.prediction_paper_capital_usd)
        mtm_map: dict[str, dict[str, Any]] = {}
        for pos in ledger_obj.state.get("positions") or []:
            mid = pos.get("market_id")
            matches = [r for r in scored if r.get("market_id") == mid]
            if len(matches) != 1:
                continue
            row = matches[0]
            result = _exit_fill(pos, row, None, ref_now)
            if result:
                mtm_map[mid] = {
                    **_liquidation_mark(pos, result[0]),
                    "seconds_to_expiry": row.get("seconds_to_expiry"),
                    "calibrated_prob_yes": row.get("calibrated_prob_yes"),
                }
        if mtm_map:
            ledger_obj.mark_positions_to_market(mtm_map, now=now)
    except Exception:  # noqa: BLE001
        logging.getLogger(__name__).warning("无法核实当前持仓的可成交估值，保留原记录")

    if norm_horizon == "crypto_5m15m":
        scored.sort(
            key=lambda x: (
                0 if x.get("window_started", True) else 1,
                0 if x["action"] != "PASS" else 1,
                int(x.get("short_interval_sec") or 300),
                -float(x.get("net_edge_pct") or 0.0),
            )
        )
    else:
        scored.sort(key=lambda x: (0 if x["action"] != "PASS" else 1, -x["net_edge_pct"], -x["volume_usd"]))

    actionable = [x for x in scored if x["action"] != "PASS"]
    clob_l2_count = sum(1 for x in scored if x.get("book_source") == "CLOB_L2")
    if clob_l2_count > 0:
        clob_health = {
            "status": "CLOB_ONLINE",
            "ok": True,
            "clob_l2_count": clob_l2_count,
            "message": f"Polymarket CLOB L2 实时深度在线（{clob_l2_count} 场已按真实卖盘扣滑点校准）",
        }
    elif len(scored) > 0:
        clob_health = {
            "status": "CLOB_DEGRADED",
            "ok": False,
            "clob_l2_count": 0,
            "message": "Polymarket CLOB L2 盘口暂不可达（仅 Gamma 快照；自治真度铁闸已暂停自动开仓，严禁吃滞后水分）",
        }
    else:
        clob_health = {
            "status": "POLYMARKET_UNREACHABLE",
            "ok": False,
            "clob_l2_count": 0,
            "message": "Polymarket Gamma/CLOB 节点直连超时或限流（币安/嘉信直连不受影响；如需交易 Polymarket 请检查网络或代理）",
        }
    out = {
        "generated_utc": ref_now.astimezone(timezone.utc).isoformat(),
        "venue": "binance_prediction" if (norm_horizon == "binance" and binance_status and binance_status.get("ok")) else "polymarket",
        "horizon": norm_horizon,
        "query": clean_q,
        "binance_status": binance_status,
        "clob_health": clob_health,
        "auto_settled": auto_settled,
        "clob_l2_count": clob_l2_count,
        "llm_used": any(x["model_source"] == "LLM_BLIND_DEBATE" for x in scored),
        "bankroll_usd": rt_cfg.prediction_paper_capital_usd,
        "min_edge_pct": eff_min_edge,
        "kelly_fraction": rt_cfg.prediction_kelly_fraction,
        "total_scanned": len(scored),
        "actionable_count": len(actionable),
        "rows": scored,
    }
    if save_path is not None and (len(scored) > 0 or not Path(save_path).is_file()):
        atomic_write_json(save_path, out)
    return out

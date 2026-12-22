using System.Text.Json;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.Threading;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views.Research;

/// <summary>
/// AlphaForge 科学抗过拟合与零未来函数实验室（直连后端真实数学内核）：
/// 1. 因子公式防未来函数安检仪：多截断点前缀不变性实测 + 正交增量 RankIC + 防退化 + GP2013 闭式 τ*
/// 2. Stage-6 封王门禁 & 因子法医尸检与 AST 墓地（0 算力拦截证伪同构变体）
/// 3. 3 槽位物理隔离影子盲测竞技场（Ledoit-Wolf HAC z >= 1.65 · 严禁静默实盘晋升）
/// </summary>
public sealed class AlphaForgeRigorPanel : UserControl
{
    private sealed record GraveRow(string Hash, string Cause, string Formula, string Hits);
    private sealed record ArenaRow(string SlotId, string Label, string Steps, string Equity, string RetPct, string LwZ, string Slippage, string Gate);

    private readonly WorkstationHost _host;
    private readonly TextBox _formulaBox;
    private readonly ComboBox _marketBox;
    private readonly ComboBox _intervalBox;
    private readonly Border _verdictBadge;
    private readonly TextBlock _verdictTxt;
    private readonly TextBlock _verifyDetailTxt;
    private readonly TextBlock _autopsyDetailTxt;

    private readonly TextBlock _kPboGate = MakeKpi();
    private readonly TextBlock _kGraveyard = MakeKpi();
    private readonly TextBlock _kTrials = MakeKpi();
    private readonly TextBlock _kArenaSlots = MakeKpi();

    private readonly SkiaMarketGrid _graveGrid;
    private readonly SkiaMarketGrid _arenaGrid;
    private readonly TextBlock _arenaFootTxt;
    private bool _busy;

    public AlphaForgeRigorPanel(WorkstationHost host)
    {
        _host = host;

        var scroll = new ScrollViewer { Padding = new Thickness(6, 4, 10, 14) };
        var root = new StackPanel { Spacing = 10 };

        // ─── 顶部 4 格 Stage-6 科学门禁 KPI ─────────────────────────────────
        var kpiRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*,10,*,10,*") };
        kpiRow.Children.Add(MakeKpiCard("Stage-6 封王红线", _kPboGate, "#38BDF8", 0));
        kpiRow.Children.Add(MakeKpiCard("AST 尸检墓地拦截", _kGraveyard, "#F43F5E", 2));
        kpiRow.Children.Add(MakeKpiCard("多重检验有效试验账", _kTrials, "#F59E0B", 4));
        kpiRow.Children.Add(MakeKpiCard("3 槽位影子竞技场", _kArenaSlots, "#22C55E", 6));
        root.Children.Add(kpiRow);

        // ─── 模块 A：因子公式防未来函数安检仪 + 法医尸检 ────────────────────
        var inspectCard = MakeCard();
        var inspSp = new StackPanel { Spacing = 10 };

        var inspHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        inspHdr.Children.Add(new StackPanel
        {
            Spacing = 2,
            Children =
            {
                new TextBlock { Text = "因子公式防未来函数安检仪 & 法医尸检台", FontSize = 13.5, FontWeight = FontWeight.Bold },
                new TextBlock { Text = "通过篡改未来特征为 1e7 / 1e-7 / NaN 实测多截断点前缀不变性，100% 实证零前瞻泄漏并计算 GP2013 闭式最优平滑周期 τ*。", FontSize = 11, Classes = { "muted" } },
            },
        });

        _verdictTxt = new TextBlock { Text = "待检验", FontSize = 11.5, FontWeight = FontWeight.Bold, Foreground = Brushes.White };
        _verdictBadge = new Border
        {
            CornerRadius = new CornerRadius(999),
            Padding = new Thickness(12, 4),
            Background = new SolidColorBrush(Color.Parse("#334155")),
            VerticalAlignment = VerticalAlignment.Center,
            Child = _verdictTxt,
        };
        Grid.SetColumn(_verdictBadge, 1);
        inspHdr.Children.Add(_verdictBadge);
        inspSp.Children.Add(inspHdr);

        // 输入与操作行
        var inputGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,8,Auto,8,Auto,8,Auto,6,Auto,6,Auto") };
        _formulaBox = new TextBox
        {
            Text = "cs_zscore(ret_5)",
            Watermark = "输入 AlphaForge 因子表达式，如 cs_zscore(ret_5) 或 ts_ema(cs_rank(ret_20), 6)",
            FontSize = 12,
            Classes = { "mono" },
            VerticalAlignment = VerticalAlignment.Center,
        };
        Grid.SetColumn(_formulaBox, 0);
        inputGrid.Children.Add(_formulaBox);

        _marketBox = UiFactory.MakeCombo([("美股", "tradfi"), ("加密", "crypto")], width: 96, defaultIndex: 0);
        _marketBox.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(_marketBox, 2);
        inputGrid.Children.Add(_marketBox);

        _intervalBox = UiFactory.MakeCombo([("1h", "1h"), ("15m", "15m"), ("4h", "4h"), ("1d", "1d")], width: 82, defaultIndex: 0);
        _intervalBox.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(_intervalBox, 4);
        inputGrid.Children.Add(_intervalBox);

        var btnVerify = new Button { Content = "零未来函数实测", Classes = { "primary" }, FontSize = 11.5, Padding = new Thickness(12, 6) };
        btnVerify.Click += async (_, _) => { MotionEngine.PlayTactileSpring(btnVerify); await RunVerifyFormulaAsync(); };
        Grid.SetColumn(btnVerify, 6);
        inputGrid.Children.Add(btnVerify);

        var btnAutopsy = new Button { Content = "法医尸检 + τ*", Classes = { "ghost" }, FontSize = 11.5, Padding = new Thickness(10, 6) };
        btnAutopsy.Click += async (_, _) => { MotionEngine.PlayTactileSpring(btnAutopsy); await RunAutopsyAsync(); };
        Grid.SetColumn(btnAutopsy, 8);
        inputGrid.Children.Add(btnAutopsy);

        var btnEnroll = new Button { Content = "送入影子竞技场", Classes = { "ghost" }, FontSize = 11.5, Padding = new Thickness(10, 6) };
        btnEnroll.Click += async (_, _) => { MotionEngine.PlayTactileSpring(btnEnroll); await RunEnrollArenaAsync(); };
        Grid.SetColumn(btnEnroll, 10);
        inputGrid.Children.Add(btnEnroll);

        inspSp.Children.Add(inputGrid);

        // 快速示例胶囊（含 1 个反例用于自证防泄漏拦截）
        var sampleRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6 };
        sampleRow.Children.Add(new TextBlock { Text = "示例:", FontSize = 11, Classes = { "muted" }, VerticalAlignment = VerticalAlignment.Center });
        foreach (var (lbl, expr) in new[]
        {
            ("横截面 5 期动量", "cs_zscore(ret_5)"),
            ("排序反转", "cs_rank(-ret_1)"),
            ("风险中性残差", "cs_zscore(resid_ret_20)"),
            ("⚠ 未来函数拦截反例", "ts_delay(ret_1, -1)"),
        })
        {
            string e = expr;
            var chip = new Button
            {
                Content = lbl,
                FontSize = 10.5,
                Padding = new Thickness(8, 2),
                CornerRadius = new CornerRadius(5),
                Cursor = new Cursor(StandardCursorType.Hand),
            };
            chip.Click += (_, _) => _formulaBox.Text = e;
            sampleRow.Children.Add(chip);
        }
        inspSp.Children.Add(sampleRow);

        // 双栏输出：左前缀与正交检验 / 右尸检与 GP2013 τ*
        var resGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("*,10,*") };
        _verifyDetailTxt = new TextBlock { Text = "点击「零未来函数实测」立即在真实面板上执行前缀因果扰动测试与正交增量 IC 评估。", FontSize = 11.5, LineHeight = 19, TextWrapping = TextWrapping.Wrap };
        _autopsyDetailTxt = new TextBlock { Text = "点击「法医尸检 + τ*」执行严格样本内 (IS) 失效归因与 Gârleanu-Pedersen (2013) 闭式最优平滑周期求解。", FontSize = 11.5, LineHeight = 19, TextWrapping = TextWrapping.Wrap };

        var boxL = MakeSubBox("因果前缀不变性 & 正交增量 IC", _verifyDetailTxt);
        var boxR = MakeSubBox("法医尸检报告 & GP2013 闭式 τ*", _autopsyDetailTxt);
        Grid.SetColumn(boxL, 0);
        Grid.SetColumn(boxR, 2);
        resGrid.Children.Add(boxL);
        resGrid.Children.Add(boxR);
        inspSp.Children.Add(resGrid);

        inspectCard.Child = inspSp;
        root.Children.Add(inspectCard);

        // ─── 模块 B：3 槽位物理隔离影子盲测竞技场 ────────────────────────────
        var arenaCard = MakeCard();
        var arenaSp = new StackPanel { Spacing = 8 };
        var arenaHdr = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto") };
        arenaHdr.Children.Add(new StackPanel
        {
            Spacing = 2,
            Children =
            {
                new TextBlock { Text = "3 槽位物理隔离影子盲测竞技场 (Shadow Paper Arena)", FontSize = 13.5, FontWeight = FontWeight.Bold },
                new TextBlock { Text = "同一时刻同一报价同步虚拟撮合对比基准槽，按 Ledoit-Wolf (2008) HAC z ≥ 1.65 与滑点预算打分；严禁静默实盘晋升。", FontSize = 11, Classes = { "muted" } },
            },
        });
        var arenaBtns = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        var btnStep = new Button { Content = "推进影子步进 (+1 Step)", Classes = { "primary" }, FontSize = 11, Padding = new Thickness(11, 5) };
        btnStep.Click += async (_, _) => { MotionEngine.PlayTactileSpring(btnStep); await RunStepArenaAsync(); };
        var btnEval = new Button { Content = "重算 Ledoit-Wolf 排行", Classes = { "ghost" }, FontSize = 11, Padding = new Thickness(10, 5) };
        btnEval.Click += async (_, _) => { MotionEngine.PlayTactileSpring(btnEval); await RefreshAsync(forceNetwork: true); };
        arenaBtns.Children.Add(btnStep);
        arenaBtns.Children.Add(btnEval);
        Grid.SetColumn(arenaBtns, 1);
        arenaHdr.Children.Add(arenaBtns);
        arenaSp.Children.Add(arenaHdr);

        _arenaGrid = new SkiaMarketGrid { Height = 168, EmptyText = "暂无入槽挑战者 · 点击上方「送入影子竞技场」将通过防泄漏检验的因子加入 3 槽位盲测" };
        _arenaGrid.SetColumns(
            new MarketGridColumn("槽位", 0, 0.10f, GridColKind.Badge),
            new MarketGridColumn("挑战者配方/表达式", 0, 0.28f),
            new MarketGridColumn("步数", 0, 0.08f, GridColKind.Numeric),
            new MarketGridColumn("虚拟净值", 0, 0.13f, GridColKind.Numeric),
            new MarketGridColumn("前向收益", 0, 0.11f, GridColKind.Pnl),
            new MarketGridColumn("LW-HAC z", 0, 0.10f, GridColKind.Numeric),
            new MarketGridColumn("实测滑点", 0, 0.10f, GridColKind.Numeric),
            new MarketGridColumn("晋升门禁", 0, 0.10f, GridColKind.Badge));
        arenaSp.Children.Add(_arenaGrid);

        _arenaFootTxt = new TextBlock { Text = "安全锁：paper_only=true · live_unlock_allowed=false（仅人类在审批闸门二次确认后方可进入实盘候选）", FontSize = 10.5, Classes = { "muted" } };
        arenaSp.Children.Add(_arenaFootTxt);
        arenaCard.Child = arenaSp;
        root.Children.Add(arenaCard);

        // ─── 模块 C：AST 因子尸检墓地（0 算力拦截历史证伪同构变体） ──────────
        var graveCard = MakeCard();
        var graveSp = new StackPanel { Spacing = 8 };
        graveSp.Children.Add(new TextBlock { Text = "AST 规范化尸检墓地（Autopsy Graveyard）", FontSize = 13, FontWeight = FontWeight.Bold });
        _graveGrid = new SkiaMarketGrid { Height = 185, EmptyText = "AST 尸检墓地当前为空（淘汰的纯噪声因子会自动葬入并 0 算力拦截同构变体）" };
        _graveGrid.SetColumns(
            new MarketGridColumn("AST 指纹", 0, 0.18f, GridColKind.Symbol),
            new MarketGridColumn("证伪根因", 0, 0.22f, GridColKind.Badge),
            new MarketGridColumn("原始表达式", 0, 0.48f),
            new MarketGridColumn("拦截次数", 0, 0.12f, GridColKind.Numeric));
        _graveGrid.RowDoubleClicked += obj =>
        {
            if (obj is GraveRow g && !string.IsNullOrWhiteSpace(g.Formula))
            {
                _formulaBox.Text = g.Formula;
                _host.Toast($"已回填墓地因子 #{g.Hash} 至上方安检仪");
            }
        };
        graveSp.Children.Add(_graveGrid);
        graveCard.Child = graveSp;
        root.Children.Add(graveCard);

        scroll.Content = root;
        Content = scroll;
    }

    public void PrefillFormula(string formula)
    {
        if (!string.IsNullOrWhiteSpace(formula))
            _formulaBox.Text = formula.Trim();
    }

    private string CurrentMarket() => UiFactory.GetComboTag(_marketBox, "tradfi");
    private string CurrentInterval() => UiFactory.GetComboTag(_intervalBox, "1h");

    public async Task RefreshAsync(bool forceNetwork = false)
    {
        var ovRes = await _host.Api.GetSwrAsync("/api/research/rigor/overview", TimeSpan.FromSeconds(8), forceNetwork: forceNetwork, suppressAuthEvent: true, timeoutSec: 12);
        if (!ovRes.Ok)
        {
            Dispatcher.UIThread.Post(() =>
            {
                _kPboGate.Text = "PBO≤0.25 · DSR≥0.95";
                _kGraveyard.Text = "等待后端重载";
                _kTrials.Text = "重启 8770 看板生效";
                _kArenaSlots.Text = "0 / 3 槽位";
                _arenaFootTxt.Text = $"提示：/api/research/rigor/overview 返回 {ovRes.Error}（若 8770 为旧进程，重启后端看板即实时联动）";
            });
            return;
        }

        var d = ovRes.Data;
        var gates = d.GetObj("stage6_gates");
        double pboMax = gates.GetNum("cpcv_pbo_max", 0.25);
        double dsrMin = gates.GetNum("dsr_min_prob", 0.95);
        double lwZ = gates.GetNum("arena_min_lw_z", 1.65);

        var grav = d.GetObj("graveyard");
        int gravCnt = (int)grav.GetNum("count", 0);
        int gravHits = (int)grav.GetNum("total_blocked_hits", 0);

        var evo = d.GetObj("evolution");
        double effTrials = evo.GetNum("effective_trials", 0);
        int cycles = (int)evo.GetNum("total_cycles", 0);

        var graveRows = new List<GraveRow>();
        foreach (var g in grav.GetArr("entries"))
        {
            string expr = g.GetStr("sample_formula", "formula", "reason");
            graveRows.Add(new GraveRow(
                g.GetStr("canonical_hash", "hash"),
                g.GetStr("cause", "reason"),
                string.IsNullOrWhiteSpace(expr) ? g.GetStr("reason") : expr,
                g.GetNum("hit_count", g.GetNum("hits", 0)).ToString("0")));
        }

        var arena = d.GetObj("arena");
        var arenaRows = ParseArenaRows(arena);

        Dispatcher.UIThread.Post(() =>
        {
            _kPboGate.Text = $"PBO≤{pboMax:F2} · DSR≥{dsrMin:F2}";
            _kGraveyard.Text = $"{gravCnt} 葬入 · 拦截 {gravHits} 次";
            _kTrials.Text = $"N_eff={effTrials:F1} · {cycles} 轮";
            _kArenaSlots.Text = $"{arenaRows.Count(r => r.SlotId.StartsWith("slot_", StringComparison.OrdinalIgnoreCase))} / 3 活跃 · z≥{lwZ:F2}";
            _graveGrid.SetRows(graveRows, r => [r.Hash, r.Cause, r.Formula, r.Hits]);
            _arenaGrid.SetRows(arenaRows, r => [r.SlotId, r.Label, r.Steps, r.Equity, r.RetPct, r.LwZ, r.Slippage, r.Gate]);
        });
    }

    private static List<ArenaRow> ParseArenaRows(JsonElement arena)
    {
        var list = new List<ArenaRow>();
        var bench = arena.GetObj("benchmark");
        if (bench.ValueKind == JsonValueKind.Object && bench.GetNum("equity_usd", 0) > 0)
        {
            list.Add(new ArenaRow(
                "BENCH",
                "等权买入持有基准槽",
                bench.GetNum("step_count", 0).ToString("0"),
                $"${bench.GetNum("equity_usd", 10000):N2}",
                $"{bench.GetNum("forward_return_pct", 0):+0.00;-0.00}%",
                "0.00",
                $"{bench.GetNum("realized_slippage_bps", 0):F1}bps",
                "基准对照"));
        }
        foreach (var e in arena.GetArr("leaderboard", "entries"))
        {
            bool pass = e.GetBool("eligible_for_promotion", e.GetBool("passed_gate", false));
            list.Add(new ArenaRow(
                e.GetStr("slot_id", "id"),
                e.GetStr("formula", "label_cn", "recipe_id"),
                e.GetNum("step_count", 0).ToString("0"),
                $"${e.GetNum("equity_usd", 10000):N2}",
                $"{e.GetNum("forward_return_pct", 0):+0.00;-0.00}%",
                $"{e.GetNum("lw_z_stat", 0):F2}",
                $"{e.GetNum("realized_slippage_bps", 0):F1}bps",
                pass ? "待人工批" : "盲测中"));
        }
        return list;
    }

    private async Task RunVerifyFormulaAsync()
    {
        if (_busy) return;
        string formula = (_formulaBox.Text ?? string.Empty).Trim();
        if (string.IsNullOrEmpty(formula)) { _host.Toast("请先输入因子公式", "warn"); return; }

        _busy = true;
        SetVerdict("检验中…", "#2563EB");
        try
        {
            var res = await _host.Api.PostAsync("/api/research/rigor/verify-formula", new
            {
                formula,
                market = CurrentMarket(),
                interval = CurrentInterval(),
                n_bars = 160,
            });
            if (!res.Ok)
            {
                SetVerdict("请求失败", "#DC2626");
                _verifyDetailTxt.Text = $"错误：{res.Error}";
                return;
            }
            var d = res.Data;
            string verdict = d.GetStr("verdict");
            if (verdict == "COMPILE_ERROR" || !d.GetBool("ok", true))
            {
                SetVerdict("已拦截 · 语法/非法前瞻算子", "#DC2626");
                _verifyDetailTxt.Text = $"拦截原因：{d.GetStr("error")}\nAST Hash：{d.GetStr("canonical_hash")}";
                return;
            }

            var pre = d.GetObj("prefix_invariance");
            var ort = d.GetObj("orthogonality");
            var deg = d.GetObj("anti_degeneracy");
            var gp = d.GetObj("gp2013_tau");
            bool invPass = pre.GetBool("passed", false);

            (string badgeTxt, string color) = verdict switch
            {
                "PASS" => ("PASS · 零未来函数通过", "#16A34A"),
                "LEAKAGE_BLOCKED" => ("BLOCK · 检测到未来函数泄漏", "#DC2626"),
                "GRAVEYARD_HIT" => ("BLOCK · 命中 AST 尸检墓地", "#EA580C"),
                _ => ("WEAK · 因果合规但信号偏弱", "#D97706"),
            };
            SetVerdict(badgeTxt, color);

            _verifyDetailTxt.Text =
                $"数据源: {d.GetStr("data_source")} ({d.GetNum("bars_evaluated", 0):0} bars · AST #{d.GetStr("canonical_hash")})\n" +
                $"前缀不变性: {(invPass ? "绝对通过 (0 未来函数)" : "失败！未来段篡改污染历史")} · max|Δ| = {pre.GetNum("max_abs_diff", 0):E2}\n" +
                $"横截面 RankIC: {ort.GetNum("gross_ic_mean", 0):F4} · Newey-West HAC t = {ort.GetNum("gross_hac_t", 0):F2}\n" +
                $"防退化审计: {(deg.GetBool("passed", false) ? "通过" : "未通过")} · GP2013 闭式最优平滑 τ* = {gp.GetNum("tau_gp", 0):0} bars (AR1={gp.GetNum("rho_1", 0):F3})";
        }
        finally
        {
            _busy = false;
        }
    }

    private async Task RunAutopsyAsync()
    {
        if (_busy) return;
        string formula = (_formulaBox.Text ?? string.Empty).Trim();
        if (string.IsNullOrEmpty(formula)) { _host.Toast("请先输入因子公式", "warn"); return; }

        _busy = true;
        _autopsyDetailTxt.Text = "正在样本内 (IS 前 70% 截段) 执行法医尸检…";
        try
        {
            var res = await _host.Api.PostAsync("/api/research/rigor/autopsy", new
            {
                formula,
                market = CurrentMarket(),
                interval = CurrentInterval(),
                fee_bps = 5.0,
                n_bars = 160,
            });
            if (!res.Ok)
            {
                _autopsyDetailTxt.Text = $"尸检失败：{res.Error}";
                return;
            }
            var rep = res.Data.GetObj("report");
            var gp = res.Data.GetObj("gp2013_tau");
            string repair = rep.GetStr("repair_formula");
            _autopsyDetailTxt.Text =
                $"法医诊断根因: {rep.GetStr("cause")} · AST #{rep.GetStr("canonical_hash")}\n" +
                $"样本内 IS 截断: {res.Data.GetNum("is_bars_slice", 0):0} bars · Gross IC={rep.GetNum("gross_ic_mean", 0):F4} · Net Sharpe={rep.GetNum("net_sharpe_is", 0):F2}\n" +
                $"左尾风险 CVaR5/σ = {rep.GetNum("cvar_5_std_ratio", 0):F2} · 方向一致性 = {rep.GetNum("sign_consistency", 0):P0}\n" +
                $"GP2013 闭式解: τ* = {gp.GetNum("tau_gp", 0):0} (半衰期 {gp.GetNum("half_life_bars", 0):F1} bars · fee={gp.GetNum("fee_bps", 5):F1}bps)\n" +
                $"确定性单步修复建议: {(string.IsNullOrWhiteSpace(repair) ? "无修复价值（建议葬入墓地）" : repair)}\n" +
                $"摘要: {rep.GetStr("summary_cn")}";
        }
        finally
        {
            _busy = false;
        }
    }

    private async Task RunEnrollArenaAsync()
    {
        if (_busy) return;
        string formula = (_formulaBox.Text ?? string.Empty).Trim();
        if (string.IsNullOrEmpty(formula)) { _host.Toast("请先输入因子公式", "warn"); return; }

        _busy = true;
        try
        {
            var res = await _host.Api.PostAsync("/api/research/arena/enroll", new
            {
                formula,
                market = CurrentMarket(),
                interval = CurrentInterval(),
                label_cn = formula,
            });
            if (!res.Ok || !res.Data.GetBool("ok", false))
            {
                string err = res.Ok ? res.Data.GetStr("error") : res.Error;
                _host.Toast($"入槽拦截：{err}", "error");
                return;
            }
            _host.Toast($"已入驻影子盲测竞技场 {res.Data.GetStr("slot_id")}（{res.Data.GetStr("action")}）");
            await RefreshAsync(forceNetwork: true);
        }
        finally
        {
            _busy = false;
        }
    }

    private async Task RunStepArenaAsync()
    {
        if (_busy) return;
        _busy = true;
        try
        {
            var res = await _host.Api.PostAsync("/api/research/arena/step", new { fee_bps = 4.0 });
            if (!res.Ok || !res.Data.GetBool("ok", false))
            {
                string err = res.Ok ? res.Data.GetStr("error") : res.Error;
                _host.Toast($"步进提示：{err}", "warn");
                return;
            }
            _host.Toast($"影子竞技场同步推进 +1 Step（报价源：{res.Data.GetStr("quote_source")}）");
            await RefreshAsync(forceNetwork: true);
        }
        finally
        {
            _busy = false;
        }
    }

    private void SetVerdict(string text, string bgHex)
    {
        _verdictTxt.Text = text;
        _verdictBadge.Background = new SolidColorBrush(Color.Parse(bgHex));
    }

    private static TextBlock MakeKpi() => new() { Text = "--", FontSize = 14, FontWeight = FontWeight.SemiBold };

    private static Border MakeKpiCard(string title, TextBlock val, string accentHex, int col)
    {
        var b = new Border
        {
            CornerRadius = new CornerRadius(9),
            Padding = new Thickness(12, 9),
            BorderThickness = new Thickness(1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceCardBrush"),
            Child = new StackPanel
            {
                Spacing = 4,
                Children =
                {
                    new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 6,
                        Children =
                        {
                            new Border { Width = 6, Height = 6, CornerRadius = new CornerRadius(3), Background = new SolidColorBrush(Color.Parse(accentHex)), VerticalAlignment = VerticalAlignment.Center },
                            new TextBlock { Text = title, FontSize = 11, Classes = { "muted" } },
                        },
                    },
                    val,
                },
            },
        };
        Grid.SetColumn(b, col);
        return b;
    }

    private static Border MakeCard() => new()
    {
        CornerRadius = new CornerRadius(10),
        Padding = new Thickness(14, 12),
        BorderThickness = new Thickness(1),
        [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
        [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceCardBrush"),
    };

    private static Border MakeSubBox(string title, TextBlock body) => new()
    {
        CornerRadius = new CornerRadius(8),
        Padding = new Thickness(10, 8),
        BorderThickness = new Thickness(1),
        [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
        [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBgAltBrush"),
        Child = new StackPanel
        {
            Spacing = 5,
            Children =
            {
                new TextBlock { Text = title, FontSize = 11.5, FontWeight = FontWeight.SemiBold },
                body,
            },
        },
    };
}

using System.Text.Json;
using System.Text.Json.Serialization;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

public enum SplitAxis
{
    Horizontal, // 左右分栏 (Columns)
    Vertical,   // 上下分栏 (Rows)
}

public sealed class WorkspaceLayoutNode
{
    public bool IsSplit { get; set; }
    public SplitAxis Axis { get; set; } = SplitAxis.Horizontal;
    public double Ratio { get; set; } = 0.5;
    public WorkspaceLayoutNode? First { get; set; }
    public WorkspaceLayoutNode? Second { get; set; }

    // 叶子节点属性
    public string PaneId { get; set; } = Guid.NewGuid().ToString("N")[..8];
    public string ModuleKind { get; set; } = "kline";
    public LinkGroup LinkGroup { get; set; } = LinkGroup.Blue;
    public string Market { get; set; } = "tradfi";
    public string Symbol { get; set; } = "NVDA";
    public string Interval { get; set; } = "1h";

    public static WorkspaceLayoutNode Leaf(
        string moduleKind,
        LinkGroup linkGroup = LinkGroup.Blue,
        string market = "tradfi",
        string symbol = "NVDA",
        string interval = "1h") => new()
    {
        IsSplit = false,
        PaneId = Guid.NewGuid().ToString("N")[..8],
        ModuleKind = moduleKind,
        LinkGroup = linkGroup,
        Market = market,
        Symbol = symbol,
        Interval = interval,
    };

    public static WorkspaceLayoutNode Split(SplitAxis axis, double ratio, WorkspaceLayoutNode first, WorkspaceLayoutNode second) => new()
    {
        IsSplit = true,
        Axis = axis,
        Ratio = Math.Clamp(ratio, 0.16, 0.84),
        First = first,
        Second = second,
    };
}

public sealed class WorkspacePresetDocument
{
    public string ActivePresetId { get; set; } = "us_options_desk";
    public Dictionary<string, WorkspaceLayoutNode> Layouts { get; set; } = new(StringComparer.OrdinalIgnoreCase);
}

public interface IWorkspacePaneModule : IDisposable
{
    string ModuleKind { get; }
    Control View { get; }
    void ApplyContext(string market, string symbol, string interval);
    void OnCrosshairTime(long? timestampSec);
    Task RefreshAsync(bool silent = false);
}

/// <summary>
/// 借鉴 FlowSurface (data/src/layout/pane.rs) 的纯原生 Avalonia 二叉树平铺停靠容器：
/// - 零第三方 Dock 框架冲突、零 AdornerWindow 爆栈风险
/// - 支持任意面板横拆 / 纵拆 / 最大化聚焦 / 关闭 / 模块热切换 / 色标组联动
/// - 严格最小尺寸守卫 + 防重入比例记录 + JSON 布局自动持久化
/// </summary>
public sealed class TilingWorkspaceHost : UserControl
{
    public const string PersistFileName = "workspaces_v2.json";
    private const double MinPaneWidth = 220;
    private const double MinPaneHeight = 140;
    private const double SplitterSize = 5;

    private readonly WorkspaceLinkBroker _broker;
    private readonly Func<WorkspaceLayoutNode, IWorkspacePaneModule> _moduleFactory;
    private readonly IReadOnlyList<(string Key, string Label)> _moduleCatalog;

    private readonly Border _rootContainer = new();
    private readonly Dictionary<string, IWorkspacePaneModule> _liveModules = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, WorkspaceLayoutNode> _leafIndex = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, TextBlock> _headerSymbols = new(StringComparer.OrdinalIgnoreCase);

    private WorkspacePresetDocument _doc;
    private string? _maximizedPaneId;
    private bool _rebuilding;

    public string ActivePresetId => _doc.ActivePresetId;
    public LinkGroup PrimaryGroup => _leafIndex.Values.Select(p => p.LinkGroup).FirstOrDefault(g => g != LinkGroup.None);
    public event Action<string>? PresetChanged;

    public TilingWorkspaceHost(
        WorkspaceLinkBroker broker,
        Func<WorkspaceLayoutNode, IWorkspacePaneModule> moduleFactory,
        IReadOnlyList<(string Key, string Label)> moduleCatalog)
    {
        _broker = broker;
        _moduleFactory = moduleFactory;
        _moduleCatalog = moduleCatalog;
        _doc = LoadOrCreatePresets();

        Content = new ScrollViewer
        {
            Content = _rootContainer,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Auto,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
        };
        SizeChanged += (_, _) => SizeWorkspace();
        _broker.ChannelUpdated += OnChannelUpdated;
        _broker.CrosshairMoved += OnCrosshairMoved;
        RebuildVisualTree();
    }

    public static WorkspacePresetDocument BuildDefaultPresets()
    {
        return new WorkspacePresetDocument
        {
            ActivePresetId = "us_options_desk",
            Layouts = new Dictionary<string, WorkspaceLayoutNode>(StringComparer.OrdinalIgnoreCase)
            {
                // 预设 1：美股盘口与期权工作台（左自选 + 中上K线 + 中下OPRA期权链 + 右L1/L2盘口）
                ["us_options_desk"] = WorkspaceLayoutNode.Split(
                    SplitAxis.Horizontal, 0.22,
                    WorkspaceLayoutNode.Leaf("watchlist", LinkGroup.Blue, "tradfi", "NVDA", "1h"),
                    WorkspaceLayoutNode.Split(
                        SplitAxis.Horizontal, 0.74,
                        WorkspaceLayoutNode.Split(
                            SplitAxis.Vertical, 0.58,
                            WorkspaceLayoutNode.Leaf("kline", LinkGroup.Blue, "tradfi", "NVDA", "1h"),
                            WorkspaceLayoutNode.Leaf("options", LinkGroup.Blue, "tradfi", "NVDA", "1h")),
                        WorkspaceLayoutNode.Leaf("orderbook", LinkGroup.Blue, "tradfi", "NVDA", "1h"))),

                // 预设 2：加密微结构与订单流（FlowSurface 风格：左自选 + 中K线 + 右上L2深度 + 右下板块/逐笔）
                ["crypto_microstructure"] = WorkspaceLayoutNode.Split(
                    SplitAxis.Horizontal, 0.21,
                    WorkspaceLayoutNode.Leaf("watchlist", LinkGroup.Green, "crypto", "BTCUSDT", "15m"),
                    WorkspaceLayoutNode.Split(
                        SplitAxis.Horizontal, 0.68,
                        WorkspaceLayoutNode.Leaf("kline", LinkGroup.Green, "crypto", "BTCUSDT", "15m"),
                        WorkspaceLayoutNode.Split(
                            SplitAxis.Vertical, 0.56,
                            WorkspaceLayoutNode.Leaf("orderbook", LinkGroup.Green, "crypto", "BTCUSDT", "15m"),
                            WorkspaceLayoutNode.Leaf("tape", LinkGroup.Green, "crypto", "BTCUSDT", "15m")))),

                // 预设 3：多周期联动盯盘（同色标蓝组：左日线 + 右上15m + 右下5m/盘口，换票三图齐动）
                ["multi_timeframe"] = WorkspaceLayoutNode.Split(
                    SplitAxis.Horizontal, 0.52,
                    WorkspaceLayoutNode.Leaf("kline", LinkGroup.Blue, "tradfi", "SPY", "1d"),
                    WorkspaceLayoutNode.Split(
                        SplitAxis.Vertical, 0.50,
                        WorkspaceLayoutNode.Leaf("kline", LinkGroup.Blue, "tradfi", "SPY", "1h"),
                        WorkspaceLayoutNode.Leaf("kline", LinkGroup.Blue, "tradfi", "SPY", "15m"))),

                // 预设 4：市场热力扫描与主图（OpenBB 风格：左12板块热力 + 右主图+盘口）
                ["sector_scanner"] = WorkspaceLayoutNode.Split(
                    SplitAxis.Horizontal, 0.44,
                    WorkspaceLayoutNode.Leaf("heatmap", LinkGroup.Amber, "tradfi", "NVDA", "1d"),
                    WorkspaceLayoutNode.Split(
                        SplitAxis.Vertical, 0.62,
                        WorkspaceLayoutNode.Leaf("kline", LinkGroup.Amber, "tradfi", "NVDA", "1h"),
                        WorkspaceLayoutNode.Leaf("orderbook", LinkGroup.Amber, "tradfi", "NVDA", "1h"))),
            },
        };
    }

    private static WorkspacePresetDocument LoadOrCreatePresets()
    {
        var defaults = BuildDefaultPresets();
        try
        {
            var loaded = DesktopPaths.ReadJson<WorkspacePresetDocument>(PersistFileName);
            if (loaded != null && loaded.Layouts != null && loaded.Layouts.Count > 0)
            {
                foreach (var kv in defaults.Layouts)
                {
                    if (!loaded.Layouts.ContainsKey(kv.Key))
                        loaded.Layouts[kv.Key] = kv.Value;
                }
                if (string.IsNullOrWhiteSpace(loaded.ActivePresetId) || !loaded.Layouts.ContainsKey(loaded.ActivePresetId))
                    loaded.ActivePresetId = defaults.ActivePresetId;
                return loaded;
            }
        }
        catch { }
        if (FirstRunDetector.LoadPreferences() is { Completed: true, Market: "crypto-exchange" })
            defaults.ActivePresetId = "crypto_microstructure";
        return defaults;
    }

    public void SaveLayouts()
    {
        DesktopPaths.WriteJsonAtomic(PersistFileName, _doc, indented: true);
    }

    public void SwitchPreset(string presetId)
    {
        if (!_doc.Layouts.ContainsKey(presetId)) return;
        _doc.ActivePresetId = presetId;
        _maximizedPaneId = null;
        SaveLayouts();
        RebuildVisualTree();
        PresetChanged?.Invoke(presetId);
    }

    public void ResetCurrentPreset()
    {
        var defaults = BuildDefaultPresets();
        if (defaults.Layouts.TryGetValue(_doc.ActivePresetId, out var defNode))
        {
            _doc.Layouts[_doc.ActivePresetId] = defNode;
            _maximizedPaneId = null;
            SaveLayouts();
            RebuildVisualTree();
        }
    }

    internal void RefreshSource(string market)
    {
        foreach (var (id, module) in _liveModules)
        {
            if (!_leafIndex.TryGetValue(id, out var leaf)) continue;
            if (module.ModuleKind == "watchlist")
            {
                _ = module.RefreshAsync(true);
                continue;
            }
            if (leaf.Market != market && module.ModuleKind != "heatmap") continue;
            module.ApplyContext(leaf.Market, leaf.Symbol, leaf.Interval);
        }
    }

    public async Task RefreshAllPanesAsync(bool silent = false)
    {
        var mods = _liveModules.Values.ToList();
        var tasks = mods.Select(m => SafeRefreshAsync(m, silent));
        await Task.WhenAll(tasks);
    }

    private static async Task SafeRefreshAsync(IWorkspacePaneModule m, bool silent)
    {
        try { await m.RefreshAsync(silent); } catch { }
    }

    private WorkspaceLayoutNode GetActiveRoot()
    {
        if (_doc.Layouts.TryGetValue(_doc.ActivePresetId, out var root) && root != null)
            return root;
        var def = BuildDefaultPresets();
        _doc.ActivePresetId = def.ActivePresetId;
        _doc.Layouts[_doc.ActivePresetId] = def.Layouts[_doc.ActivePresetId];
        return _doc.Layouts[_doc.ActivePresetId];
    }

    private void SizeWorkspace()
    {
        if (_rootContainer.Child is not Control root) return;
        _rootContainer.Width = Math.Max(root.MinWidth, Bounds.Width);
        _rootContainer.Height = Math.Max(root.MinHeight, Bounds.Height);
    }

    private void RebuildVisualTree()
    {
        if (_rebuilding) return;
        _rebuilding = true;
        try
        {
            _leafIndex.Clear();
            _headerSymbols.Clear();
            var rootNode = GetActiveRoot();
            var activeIds = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            CollectLeaves(rootNode, activeIds);

            // 清理已关闭面板的模块实例
            foreach (string deadId in _liveModules.Keys.Where(id => !activeIds.Contains(id)).ToList())
            {
                try { _liveModules[deadId].Dispose(); } catch { }
                _liveModules.Remove(deadId);
            }

            if (!string.IsNullOrEmpty(_maximizedPaneId) && _leafIndex.TryGetValue(_maximizedPaneId, out var maxLeaf))
            {
                _rootContainer.Child = BuildLeafChrome(maxLeaf, isSolo: true);
            }
            else
            {
                _maximizedPaneId = null;
                bool isSolo = _leafIndex.Count <= 1;
                _rootContainer.Child = BuildNodeControl(rootNode, isSolo);
            }
            SizeWorkspace();
        }
        finally
        {
            _rebuilding = false;
        }
    }

    private void CollectLeaves(WorkspaceLayoutNode node, HashSet<string> ids)
    {
        if (node.IsSplit && node.First != null && node.Second != null)
        {
            CollectLeaves(node.First, ids);
            CollectLeaves(node.Second, ids);
            return;
        }
        if (string.IsNullOrWhiteSpace(node.PaneId))
            node.PaneId = Guid.NewGuid().ToString("N")[..8];
        ids.Add(node.PaneId);
        _leafIndex[node.PaneId] = node;
    }

    private Control BuildNodeControl(WorkspaceLayoutNode node, bool isSolo)
    {
        if (!node.IsSplit || node.First == null || node.Second == null)
            return BuildLeafChrome(node, isSolo);

        double r1 = Math.Clamp(node.Ratio, 0.16, 0.84);
        double r2 = 1.0 - r1;

        var g = new Grid();
        var c1 = BuildNodeControl(node.First, false);
        var c2 = BuildNodeControl(node.Second, false);

        if (node.Axis == SplitAxis.Horizontal)
        {
            g.MinWidth = c1.MinWidth + SplitterSize + c2.MinWidth;
            g.MinHeight = Math.Max(c1.MinHeight, c2.MinHeight);
            g.ColumnDefinitions = new ColumnDefinitions
            {
                new ColumnDefinition(r1, GridUnitType.Star) { MinWidth = c1.MinWidth },
                new ColumnDefinition(SplitterSize, GridUnitType.Pixel),
                new ColumnDefinition(r2, GridUnitType.Star) { MinWidth = c2.MinWidth },
            };
            var splitter = new GridSplitter
            {
                ResizeDirection = GridResizeDirection.Columns,
                Classes = { "bento-split" },
                HorizontalAlignment = HorizontalAlignment.Stretch,
                VerticalAlignment = VerticalAlignment.Stretch,
                Cursor = new Cursor(StandardCursorType.SizeWestEast),
            };
            splitter.DragCompleted += (_, _) =>
            {
                double w1 = g.ColumnDefinitions[0].ActualWidth;
                double w2 = g.ColumnDefinitions[2].ActualWidth;
                if (w1 + w2 > 40)
                {
                    node.Ratio = Math.Clamp(w1 / (w1 + w2), 0.16, 0.84);
                    SaveLayouts();
                }
            };
            Grid.SetColumn(c1, 0);
            Grid.SetColumn(splitter, 1);
            Grid.SetColumn(c2, 2);
            g.Children.Add(c1);
            g.Children.Add(splitter);
            g.Children.Add(c2);
        }
        else
        {
            g.MinWidth = Math.Max(c1.MinWidth, c2.MinWidth);
            g.MinHeight = c1.MinHeight + SplitterSize + c2.MinHeight;
            g.RowDefinitions = new RowDefinitions
            {
                new RowDefinition(r1, GridUnitType.Star) { MinHeight = c1.MinHeight },
                new RowDefinition(SplitterSize, GridUnitType.Pixel),
                new RowDefinition(r2, GridUnitType.Star) { MinHeight = c2.MinHeight },
            };
            var splitter = new GridSplitter
            {
                ResizeDirection = GridResizeDirection.Rows,
                Classes = { "bento-split-h" },
                HorizontalAlignment = HorizontalAlignment.Stretch,
                VerticalAlignment = VerticalAlignment.Stretch,
                Cursor = new Cursor(StandardCursorType.SizeNorthSouth),
            };
            splitter.DragCompleted += (_, _) =>
            {
                double h1 = g.RowDefinitions[0].ActualHeight;
                double h2 = g.RowDefinitions[2].ActualHeight;
                if (h1 + h2 > 40)
                {
                    node.Ratio = Math.Clamp(h1 / (h1 + h2), 0.16, 0.84);
                    SaveLayouts();
                }
            };
            Grid.SetRow(c1, 0);
            Grid.SetRow(splitter, 1);
            Grid.SetRow(c2, 2);
            g.Children.Add(c1);
            g.Children.Add(splitter);
            g.Children.Add(c2);
        }
        return g;
    }

    private Control BuildLeafChrome(WorkspaceLayoutNode leaf, bool isSolo)
    {
        // 如果绑定了色标组，初始化时先对齐组内权威标的
        if (leaf.LinkGroup != LinkGroup.None)
        {
            var ch = _broker.GetChannel(leaf.LinkGroup);
            leaf.Market = ch.Market;
            leaf.Symbol = ch.Symbol;
        }

        if (!_liveModules.TryGetValue(leaf.PaneId, out var mod) || !string.Equals(mod.ModuleKind, leaf.ModuleKind, StringComparison.OrdinalIgnoreCase))
        {
            if (mod != null)
            {
                try { mod.Dispose(); } catch { }
            }
            mod = _moduleFactory(leaf);
            _liveModules[leaf.PaneId] = mod;
            mod.ApplyContext(leaf.Market, leaf.Symbol, leaf.Interval);
        }
        else if (mod.View.Parent is Decorator oldDec)
        {
            oldDec.Child = null;
        }
        else if (mod.View.Parent is Panel oldPanel)
        {
            oldPanel.Children.Remove(mod.View);
        }

        var frame = new Border
        {
            MinWidth = leaf.ModuleKind switch { "kline" => 300, "heatmap" => 350, _ => MinPaneWidth },
            MinHeight = leaf.ModuleKind switch { "kline" => 230, "heatmap" => 350, "options" => 224, _ => MinPaneHeight },
            Classes = { "bento-pane" },
        };

        var rootGrid = new Grid { RowDefinitions = new RowDefinitions("28,*") };

        // ─── 28px 紧凑专业面板标题栏（FlowSurface / Quantower 风格） ─────
        var header = new Border
        {
            Height = UiScale.DenseRow,
            Padding = new Thickness(UiScale.Inset, 0, UiScale.Unit, 0),
            BorderThickness = new Thickness(0, 0, 0, 1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderGroupBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBarBrush"),
        };

        var hGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*,Auto") };

        // 1) 色标联动圆点按钮（点一下在 独立 -> A蓝 -> B绿 -> C琥珀 -> D紫 之间循环）
        var linkBtn = new Button
        {
            Padding = UiScale.CompactPadding,
            CornerRadius = UiScale.Medium,
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
            Content = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = UiScale.Unit,
                VerticalAlignment = VerticalAlignment.Center,
                Children =
                {
                    new Avalonia.Controls.Shapes.Ellipse
                    {
                        Width = 8,
                        Height = 8,
                        Fill = WorkspaceLinkBroker.GroupBrush(leaf.LinkGroup),
                        VerticalAlignment = VerticalAlignment.Center,
                    },
                    new TextBlock
                    {
                        Text = WorkspaceLinkBroker.GroupShortLabel(leaf.LinkGroup),
                        FontSize = UiScale.Micro,
                        FontWeight = FontWeight.Bold,
                        Foreground = WorkspaceLinkBroker.GroupBrush(leaf.LinkGroup),
                        VerticalAlignment = VerticalAlignment.Center,
                    },
                },
            },
        };
        ToolTip.SetTip(linkBtn, "点击切换色标联动组（同色面板实时同步标的与十字光标）");
        linkBtn.Click += (_, _) =>
        {
            leaf.LinkGroup = WorkspaceLinkBroker.NextGroup(leaf.LinkGroup);
            if (leaf.LinkGroup != LinkGroup.None)
            {
                var ch = _broker.GetChannel(leaf.LinkGroup);
                leaf.Market = ch.Market;
                leaf.Symbol = ch.Symbol;
                if (_liveModules.TryGetValue(leaf.PaneId, out var m))
                    m.ApplyContext(leaf.Market, leaf.Symbol, leaf.Interval);
            }
            SaveLayouts();
            RebuildVisualTree();
        };
        Grid.SetColumn(linkBtn, 0);
        hGrid.Children.Add(linkBtn);

        // 2) 模块切换下拉（零弹窗闪屏紧凑 ComboBox）
        var modCombo = new ComboBox
        {
            FontSize = UiScale.Caption,
            MinHeight = 22,
            Height = 22,
            Padding = new Thickness(6, 0, 6, 0),
            Margin = new Thickness(4, 0, 6, 0),
            VerticalAlignment = VerticalAlignment.Center,
            BorderThickness = new Thickness(0),
            Background = Brushes.Transparent,
        };
        int selIdx = 0;
        for (int i = 0; i < _moduleCatalog.Count; i++)
        {
            modCombo.Items.Add(new ComboBoxItem { Content = _moduleCatalog[i].Label, Tag = _moduleCatalog[i].Key, FontSize = UiScale.Caption });
            if (string.Equals(_moduleCatalog[i].Key, leaf.ModuleKind, StringComparison.OrdinalIgnoreCase)) selIdx = i;
        }
        modCombo.SelectedIndex = selIdx;
        modCombo.SelectionChanged += (_, _) =>
        {
            if (modCombo.SelectedItem is ComboBoxItem cbi && cbi.Tag is string newKind
                && !string.Equals(newKind, leaf.ModuleKind, StringComparison.OrdinalIgnoreCase))
            {
                leaf.ModuleKind = newKind;
                SaveLayouts();
                RebuildVisualTree();
            }
        };
        Grid.SetColumn(modCombo, 1);
        hGrid.Children.Add(modCombo);

        // 周期在图表工具栏中显示，其他模块只跟随标的。
        var symTxt = new TextBlock
        {
            Text = leaf.Symbol,
            FontSize = UiScale.Micro,
            Classes = { "mono", "muted" },
            VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        _headerSymbols[leaf.PaneId] = symTxt;
        Grid.SetColumn(symTxt, 2);
        hGrid.Children.Add(symTxt);

        // 4) 面板微操按钮：横拆 / 纵拆 / 最大化 / 关闭
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Fine, VerticalAlignment = VerticalAlignment.Center };
        void SplitColumns() => SplitLeaf(leaf.PaneId, SplitAxis.Horizontal);
        void SplitRows() => SplitLeaf(leaf.PaneId, SplitAxis.Vertical);
        var columns = MakeTinyActionBtn("◫", "左右拆分面板", SplitColumns);
        var rows = MakeTinyActionBtn("⬒", "上下拆分面板", SplitRows);
        var close = MakeTinyActionBtn("×", "关闭此面板", () => CloseLeaf(leaf.PaneId));
        var more = MakeTinyActionBtn("⋯", "面板操作");
        more.Click += (_, _) =>
        {
            var items = new List<ActionMenuItem>
            {
                new("左右拆分面板", SplitColumns),
                new("上下拆分面板", SplitRows),
            };
            if (!isSolo) items.Add(new("关闭此面板", () => CloseLeaf(leaf.PaneId), IsDanger: true));
            UiFactory.ShowActionFlyout(more, items);
        };
        actions.Children.Add(columns);
        actions.Children.Add(rows);
        bool isMax = string.Equals(_maximizedPaneId, leaf.PaneId, StringComparison.OrdinalIgnoreCase);
        actions.Children.Add(MakeTinyActionBtn(isMax ? "❐" : "□", isMax ? "还原分屏布局" : "最大化聚焦此面板", () =>
        {
            _maximizedPaneId = isMax ? null : leaf.PaneId;
            RebuildVisualTree();
        }));
        if (!isSolo) actions.Children.Add(close);
        actions.Children.Add(more);
        header.SizeChanged += (_, e) =>
        {
            bool compact = e.NewSize.Width < 326;
            columns.IsVisible = rows.IsVisible = close.IsVisible = !compact;
            more.IsVisible = compact;
            symTxt.IsVisible = e.NewSize.Width >= 248;
        };
        Grid.SetColumn(actions, 3);
        hGrid.Children.Add(actions);

        header.Child = hGrid;
        Grid.SetRow(header, 0);
        rootGrid.Children.Add(header);

        var bodyHost = new Border { ClipToBounds = true, Child = mod.View };
        Grid.SetRow(bodyHost, 1);
        rootGrid.Children.Add(bodyHost);

        frame.Child = rootGrid;
        return frame;
    }

    private static Button MakeTinyActionBtn(string glyph, string tip, Action? onClick = null)
    {
        var btn = new Button
        {
            Content = glyph,
            FontSize = UiScale.Caption,
            Width = 22,
            Height = 20,
            Padding = new Thickness(0),
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            CornerRadius = UiScale.Medium,
            HorizontalContentAlignment = HorizontalAlignment.Center,
            VerticalContentAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
            [!Button.ForegroundProperty] = UiFactory.DynRes("TextMutedBrush"),
        };
        ToolTip.SetTip(btn, tip);
        if (onClick != null) btn.Click += (_, _) => onClick();
        return btn;
    }

    private void SplitLeaf(string paneId, SplitAxis axis)
    {
        if (_leafIndex.Count >= 8) return; // 防止无限切分挤爆最小尺寸
        var root = GetActiveRoot();
        _doc.Layouts[_doc.ActivePresetId] = ReplaceLeaf(root, paneId, leaf =>
        {
            string companionKind = leaf.ModuleKind switch
            {
                "kline" => "orderbook",
                "orderbook" => "tape",
                "watchlist" => "kline",
                _ => "kline",
            };
            var cloneNew = WorkspaceLayoutNode.Leaf(companionKind, leaf.LinkGroup, leaf.Market, leaf.Symbol, leaf.Interval);
            return WorkspaceLayoutNode.Split(axis, 0.55, leaf, cloneNew);
        });
        _maximizedPaneId = null;
        SaveLayouts();
        RebuildVisualTree();
    }

    private void CloseLeaf(string paneId)
    {
        if (_leafIndex.Count <= 1) return;
        var root = GetActiveRoot();
        var updated = RemoveLeaf(root, paneId);
        if (updated != null)
        {
            _doc.Layouts[_doc.ActivePresetId] = updated;
            if (string.Equals(_maximizedPaneId, paneId, StringComparison.OrdinalIgnoreCase))
                _maximizedPaneId = null;
            SaveLayouts();
            RebuildVisualTree();
        }
    }

    private static WorkspaceLayoutNode ReplaceLeaf(WorkspaceLayoutNode node, string targetPaneId, Func<WorkspaceLayoutNode, WorkspaceLayoutNode> replacer)
    {
        if (!node.IsSplit)
            return string.Equals(node.PaneId, targetPaneId, StringComparison.OrdinalIgnoreCase) ? replacer(node) : node;
        if (node.First != null) node.First = ReplaceLeaf(node.First, targetPaneId, replacer);
        if (node.Second != null) node.Second = ReplaceLeaf(node.Second, targetPaneId, replacer);
        return node;
    }

    private static WorkspaceLayoutNode? RemoveLeaf(WorkspaceLayoutNode node, string targetPaneId)
    {
        if (!node.IsSplit)
            return string.Equals(node.PaneId, targetPaneId, StringComparison.OrdinalIgnoreCase) ? null : node;

        var left = node.First != null ? RemoveLeaf(node.First, targetPaneId) : null;
        var right = node.Second != null ? RemoveLeaf(node.Second, targetPaneId) : null;
        if (left == null) return right;
        if (right == null) return left;
        node.First = left;
        node.Second = right;
        return node;
    }

    private void OnChannelUpdated(LinkedChannelState state)
    {
        Avalonia.Threading.Dispatcher.UIThread.Post(() =>
        {
            foreach (var kv in _leafIndex)
            {
                var leaf = kv.Value;
                if (leaf.LinkGroup != state.Group) continue;
                leaf.Market = state.Market;
                leaf.Symbol = state.Symbol;
                if (_headerSymbols.TryGetValue(leaf.PaneId, out var label)) label.Text = state.Symbol;
                if (string.Equals(leaf.PaneId, state.SourcePaneId, StringComparison.OrdinalIgnoreCase)) continue;
                if (_liveModules.TryGetValue(leaf.PaneId, out var mod))
                {
                    mod.ApplyContext(leaf.Market, leaf.Symbol, leaf.Interval);
                }
            }
        });
    }

    private void OnCrosshairMoved(LinkedCrosshairEvent ev)
    {
        // 同一界面线程内保持移动和移出事件的顺序，避免延迟的清空覆盖新读数。
        if (!Avalonia.Threading.Dispatcher.UIThread.CheckAccess())
        {
            Avalonia.Threading.Dispatcher.UIThread.Post(() => OnCrosshairMoved(ev));
            return;
        }
        foreach (var kv in _leafIndex)
        {
            var leaf = kv.Value;
            if (leaf.LinkGroup != ev.Group || !string.Equals(leaf.Symbol, ev.Symbol, StringComparison.OrdinalIgnoreCase)) continue;
            if (string.Equals(leaf.PaneId, ev.SourcePaneId, StringComparison.OrdinalIgnoreCase)) continue;
            if (_liveModules.TryGetValue(leaf.PaneId, out var mod))
                mod.OnCrosshairTime(ev.TimestampSec);
        }
    }

    public void DisposeAll()
    {
        _broker.ChannelUpdated -= OnChannelUpdated;
        _broker.CrosshairMoved -= OnCrosshairMoved;
        foreach (var mod in _liveModules.Values)
        {
            try { mod.Dispose(); } catch { }
        }
        _liveModules.Clear();
        _headerSymbols.Clear();
    }
}

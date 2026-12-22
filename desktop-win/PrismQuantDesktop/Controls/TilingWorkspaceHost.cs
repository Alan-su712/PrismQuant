using System.Text.Json;
using System.Text.Json.Serialization;
using Avalonia;
using Avalonia.Controls;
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

    private readonly WorkspaceLinkBroker _broker;
    private readonly Func<WorkspaceLayoutNode, IWorkspacePaneModule> _moduleFactory;
    private readonly IReadOnlyList<(string Key, string Label)> _moduleCatalog;

    private readonly Border _rootContainer = new();
    private readonly Dictionary<string, IWorkspacePaneModule> _liveModules = new(StringComparer.OrdinalIgnoreCase);
    private readonly Dictionary<string, WorkspaceLayoutNode> _leafIndex = new(StringComparer.OrdinalIgnoreCase);

    private WorkspacePresetDocument _doc;
    private string? _maximizedPaneId;
    private bool _rebuilding;

    public string ActivePresetId => _doc.ActivePresetId;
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

        Content = _rootContainer;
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

    private void RebuildVisualTree()
    {
        if (_rebuilding) return;
        _rebuilding = true;
        try
        {
            _leafIndex.Clear();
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
            g.ColumnDefinitions = new ColumnDefinitions
            {
                new ColumnDefinition(r1, GridUnitType.Star) { MinWidth = MinPaneWidth },
                new ColumnDefinition(5, GridUnitType.Pixel),
                new ColumnDefinition(r2, GridUnitType.Star) { MinWidth = MinPaneWidth },
            };
            var splitter = new GridSplitter
            {
                ResizeDirection = GridResizeDirection.Columns,
                Background = Brushes.Transparent,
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
            g.RowDefinitions = new RowDefinitions
            {
                new RowDefinition(r1, GridUnitType.Star) { MinHeight = MinPaneHeight },
                new RowDefinition(5, GridUnitType.Pixel),
                new RowDefinition(r2, GridUnitType.Star) { MinHeight = MinPaneHeight },
            };
            var splitter = new GridSplitter
            {
                ResizeDirection = GridResizeDirection.Rows,
                Background = Brushes.Transparent,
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
            CornerRadius = new CornerRadius(9),
            ClipToBounds = true,
            BorderThickness = new Thickness(1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceCardBrush"),
        };

        var rootGrid = new Grid { RowDefinitions = new RowDefinitions("28,*") };

        // ─── 28px 紧凑专业面板标题栏（FlowSurface / Quantower 风格） ─────
        var header = new Border
        {
            Height = 28,
            Padding = new Thickness(7, 0, 5, 0),
            BorderThickness = new Thickness(0, 0, 0, 1),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceBgAltBrush"),
        };

        var hGrid = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*,Auto") };

        // 1) 色标联动圆点按钮（点一下在 独立 -> A蓝 -> B绿 -> C琥珀 -> D紫 之间循环）
        var linkBtn = new Button
        {
            Padding = new Thickness(6, 2),
            CornerRadius = new CornerRadius(5),
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            VerticalAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
            Content = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 4,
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
                        FontSize = 10,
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
            FontSize = 11,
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
            modCombo.Items.Add(new ComboBoxItem { Content = _moduleCatalog[i].Label, Tag = _moduleCatalog[i].Key, FontSize = 11.5 });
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

        // 3) 当前标的与周期等宽微标
        var symTxt = new TextBlock
        {
            Text = $"{leaf.Symbol} · {leaf.Interval}",
            FontSize = 10.5,
            Classes = { "mono", "muted" },
            VerticalAlignment = VerticalAlignment.Center,
            TextTrimming = TextTrimming.CharacterEllipsis,
        };
        Grid.SetColumn(symTxt, 2);
        hGrid.Children.Add(symTxt);

        // 4) 面板微操按钮：横拆 / 纵拆 / 最大化 / 关闭
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
        actions.Children.Add(MakeTinyActionBtn("◫", "左右拆分面板", () => SplitLeaf(leaf.PaneId, SplitAxis.Horizontal)));
        actions.Children.Add(MakeTinyActionBtn("⬒", "上下拆分面板", () => SplitLeaf(leaf.PaneId, SplitAxis.Vertical)));
        bool isMax = string.Equals(_maximizedPaneId, leaf.PaneId, StringComparison.OrdinalIgnoreCase);
        actions.Children.Add(MakeTinyActionBtn(isMax ? "❐" : "□", isMax ? "还原分屏布局" : "最大化聚焦此面板", () =>
        {
            _maximizedPaneId = isMax ? null : leaf.PaneId;
            RebuildVisualTree();
        }));
        if (!isSolo)
        {
            actions.Children.Add(MakeTinyActionBtn("×", "关闭此面板", () => CloseLeaf(leaf.PaneId)));
        }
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

    private static Button MakeTinyActionBtn(string glyph, string tip, Action onClick)
    {
        var btn = new Button
        {
            Content = glyph,
            FontSize = 11,
            Width = 22,
            Height = 20,
            Padding = new Thickness(0),
            Background = Brushes.Transparent,
            BorderThickness = new Thickness(0),
            CornerRadius = new CornerRadius(4),
            HorizontalContentAlignment = HorizontalAlignment.Center,
            VerticalContentAlignment = VerticalAlignment.Center,
            Cursor = new Cursor(StandardCursorType.Hand),
            [!Button.ForegroundProperty] = UiFactory.DynRes("TextMutedBrush"),
        };
        ToolTip.SetTip(btn, tip);
        btn.Click += (_, _) => onClick();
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
                if (string.Equals(leaf.PaneId, state.SourcePaneId, StringComparison.OrdinalIgnoreCase)) continue;
                leaf.Market = state.Market;
                leaf.Symbol = state.Symbol;
                if (_liveModules.TryGetValue(leaf.PaneId, out var mod))
                {
                    mod.ApplyContext(leaf.Market, leaf.Symbol, leaf.Interval);
                }
            }
        });
    }

    private void OnCrosshairMoved(LinkedCrosshairEvent ev)
    {
        Avalonia.Threading.Dispatcher.UIThread.Post(() =>
        {
            foreach (var kv in _leafIndex)
            {
                var leaf = kv.Value;
                if (leaf.LinkGroup != ev.Group) continue;
                if (string.Equals(leaf.PaneId, ev.SourcePaneId, StringComparison.OrdinalIgnoreCase)) continue;
                if (_liveModules.TryGetValue(leaf.PaneId, out var mod))
                    mod.OnCrosshairTime(ev.TimestampSec);
            }
        });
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
    }
}

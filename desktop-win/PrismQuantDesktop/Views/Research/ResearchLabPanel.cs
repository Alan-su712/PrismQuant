using System.Globalization;
using System.IO;
using System.Text.Json;
using Avalonia;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Media;
using Avalonia.VisualTree;
using PrismQuantDesktop.Controls;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Views.Research;

/// <summary>本机研究结果只读对照，金额均来自同一情景，不连接交易引擎。</summary>
internal sealed class ResearchLabPanel : UserControl
{
    private readonly Func<bool> _available;
    private readonly WorkspaceTabs _markets;
    private readonly Button _reload = new() { Content = "核对文件", Classes = { "ghost" } };
    private readonly Border _body = new();
    private readonly ComboBox _study = Picker("研究问题"), _case = Picker("时间与费用");
    private readonly ComboBox _left = Picker("左侧参照"), _right = Picker("右侧比较");
    private readonly Button _view = new() { Content = "全部方案图", Classes = { "ghost" } };
    private readonly ComboBox _metric = Picker("图中比较的指标");
    private readonly Grid _head = Line();
    private readonly Grid _results = new() { ColumnDefinitions = new("2*,*"), ColumnSpacing = UiScale.Unit };
    private readonly StackPanel _rows = new(), _detail = new() { Spacing = UiScale.Inset };
    private readonly ScrollViewer _values, _facts;
    private readonly TextBlock _stamp = Label("", UiScale.Caption, "TextSecondaryBrush");
    private readonly TextBlock _status = Label("", UiScale.Caption, "WarnBrush");
    private readonly Dictionary<string, (string? Study, string? Case, string? Left, string? Right)> _choice = [];
    private string _group = "us";
    private ResearchLab? _book;
    private int _version;
    private bool _binding;

    internal ResearchLabPanel(Func<bool> available)
    {
        _available = available;
        _markets = new WorkspaceTabs([("us", "美股"), ("crypto", "加密市场"), ("prediction", "预测市场")],
            _group, SwitchMarket);
        var tools = new Grid { ColumnDefinitions = new("Auto,*,Auto"), ColumnSpacing = UiScale.Inset };
        var notice = Label("本机研究 · 只读", UiScale.Caption, "TextSecondaryBrush");
        Place(tools, _markets, 0);
        Place(tools, notice, 1);
        Place(tools, _reload, 2);
        var bar = new Border
        {
            Child = tools, CornerRadius = UiScale.Medium, Padding = new Thickness(UiScale.Unit, 0, UiScale.Gap, 0),
            [!BackgroundProperty] = UiFactory.DynRes("SurfaceBarBrush")
        };
        var root = new Grid { RowDefinitions = new("Auto,*"), RowSpacing = UiScale.Unit };
        Place(root, bar, 0);
        Place(root, _body, 0, 1);
        Content = root;

        var selectors = new Grid { ColumnDefinitions = new("*,*"), ColumnSpacing = UiScale.Gap, Margin = new Thickness(UiScale.Inset, UiScale.Gap) };
        Place(selectors, _study, 0);
        Place(selectors, _case, 1);
        var head = _head;
        Place(head, Label("比较项目", UiScale.Caption, "TextSecondaryBrush"), 0);
        Place(head, _left, 1);
        Place(head, _right, 2);
        var delta = Label("差额 · 右减左", UiScale.Caption, "TextSecondaryBrush");
        delta.TextAlignment = TextAlignment.Right;
        Place(head, delta, 3);
        head.Margin = new Thickness(UiScale.Inset, 0, UiScale.Inset, UiScale.Gap);
        var main = new Grid { RowDefinitions = new("Auto,Auto,*") };
        Place(main, selectors, 0);
        Place(main, head, 0, 1);
        _metric.Margin = head.Margin;
        Place(main, _metric, 0, 1);
        _values = Scroll(_rows);
        Place(main, _values, 0, 2);
        _detail.Margin = new Thickness(UiScale.Section);
        _facts = Scroll(_detail);
        var actions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Children = { _stamp, _view } };
        Place(_results, UiFactory.BentoPane("方案对照", actions, main), 0);
        Place(_results, UiFactory.BentoPane("研究结论", _status, _facts), 1);

        _study.SelectionChanged += (_, _) => Change(_study);
        _case.SelectionChanged += (_, _) => Change(_case);
        _left.SelectionChanged += (_, _) => Change(_left);
        _right.SelectionChanged += (_, _) => Change(_right);
        _metric.SelectionChanged += (_, _) => Change(_metric);
        _view.Click += (_, _) =>
        {
            if (_book == null || !_available()) return;
            _metric.IsVisible = !_metric.IsVisible;
            _head.IsVisible = !_metric.IsVisible;
            _view.Content = _metric.IsVisible ? "两项对照表" : "全部方案图";
            Change(_metric);
        };
        _reload.Click += async (_, _) => await LoadAsync(true);
        AttachedToVisualTree += (_, _) => { if (IsVisible) _ = LoadAsync(false); };
        DetachedFromVisualTree += (_, _) => HideReport();
    }

    private static void Place(Grid grid, Control child, int column, int row = 0)
    {
        Grid.SetColumn(child, column);
        Grid.SetRow(child, row);
        grid.Children.Add(child);
    }

    private static ScrollViewer Scroll(Control child) => new()
    {
        Content = child, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
        VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Focusable = true
    };

    private static Grid Line() => new() { ColumnDefinitions = new("1.25*,*,*,*"), ColumnSpacing = UiScale.Gap };

    private static TextBlock Label(string text, double size = UiScale.Body, string color = "TextPrimaryBrush") =>
        new()
        {
            Text = text, FontSize = size, TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center, [!ForegroundProperty] = UiFactory.DynRes(color)
        };

    private static ComboBox Picker(string name)
    {
        var picker = new ComboBox { HorizontalAlignment = HorizontalAlignment.Stretch, MinWidth = 0 };
        AutomationProperties.SetName(picker, name);
        return picker;
    }

    private static void Bind(ComboBox box, string[] names, string? selected, int fallback)
    {
        box.ItemsSource = names;
        int index = Array.IndexOf(names, selected);
        box.SelectedIndex = index >= 0 ? index : fallback;
    }

    private void SwitchMarket(string group)
    {
        if (_group == group) return;
        _group = group;
        _markets.Select(group);
        _ = LoadAsync(true);
    }

    internal void HideReport()
    {
        ++_version;
        _book = null;
        foreach (var picker in new[] { _study, _case, _left, _right, _metric })
        {
            picker.IsDropDownOpen = false;
            picker.ItemsSource = null;
        }
        _rows.Children.Clear();
        _detail.Children.Clear();
        _view.IsVisible = false;
        _metric.IsVisible = false;
        _head.IsVisible = true;
        _view.Content = "全部方案图";
        _stamp.Text = _status.Text = "";
        _body.Child = null;
        _reload.IsEnabled = _available();
        if (!_reload.IsEnabled) _choice.Clear();
    }

    private void Message(string text) => _body.Child = new Border
    {
        Classes = { "bento-pane" }, Padding = new Thickness(UiScale.Section), Child = Label(text, UiScale.Label)
    };

    internal async Task LoadAsync(bool force)
    {
        if (!IsVisible || !this.IsAttachedToVisualTree()) return;
        if (!_available())
        {
            HideReport();
            Message("研究内容已隐藏。");
            return;
        }
        if (!force && _body.Child != null) return;
        HideReport();
        _reload.IsEnabled = false;
        _body.Child = new ActivityIndicator { HorizontalAlignment = HorizontalAlignment.Center };
        int version = _version;
        string group = _group;
        ResearchLab book;
        try
        {
            book = await Task.Run(() => ResearchLab.Load(group));
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or InvalidDataException or JsonException)
        {
            if (version == _version && _available())
            {
                _reload.IsEnabled = true;
                Message(e is FileNotFoundException or DirectoryNotFoundException
                    ? "还没有这组本机研究文件。同步后点「核对文件」。"
                    : "文件或数字核对未通过。已隐藏本组数据，请恢复同一批次的原件再核对。");
            }
            return;
        }
        if (version != _version || !_available()) return;
        _book = book;
        _view.IsVisible = true;
        _reload.IsEnabled = true;
        _body.Child = _results;
        var utc = DateTimeOffset.Parse(book.AsOfUtc, CultureInfo.InvariantCulture);
        _stamp.Text = "核定于北京时间 " + utc.ToOffset(TimeSpan.FromHours(8)).ToString("yyyy-MM-dd HH:mm", CultureInfo.InvariantCulture);
        _binding = true;
        Bind(_study, book.Studies.Select(x => x.Name).ToArray(), _choice.GetValueOrDefault(group).Study, 0);
        _binding = false;
        Change(_study);
    }

    private void Change(ComboBox picker)
    {
        if (_binding || _book == null || !_available() || picker.SelectedIndex < 0) return;
        _binding = true;
        try
        {
            var study = _book.Studies[_study.SelectedIndex];
            var saved = _choice.GetValueOrDefault(_group);
            bool same = study.Name == saved.Study;
            if (picker == _study)
                Bind(_case, study.Cases.Select(x => x.Name).ToArray(), same ? saved.Case : null, 0);
            var scene = study.Cases[_case.SelectedIndex];
            if (picker == _study || picker == _case)
            {
                Bind(_metric, scene.Rows.Select(x => x.Label + " · " + x.Unit).ToArray(),
                    same ? _metric.SelectedItem as string : null, 0);
                Bind(_left, scene.Columns, same ? saved.Left : null, 0);
                Bind(_right, scene.Columns, same ? saved.Right : null, 1);
            }
            if (_left.SelectedIndex == _right.SelectedIndex)
            {
                var other = picker == _left ? _right : _left;
                string? before = picker == _left ? saved.Left : saved.Right;
                int old = Array.IndexOf(scene.Columns, before);
                other.SelectedIndex = old >= 0 && old != _right.SelectedIndex ? old : _right.SelectedIndex == 0 ? 1 : 0;
            }
            int a = _left.SelectedIndex, b = _right.SelectedIndex;
            _choice[_group] = (study.Name, scene.Name, scene.Columns[a], scene.Columns[b]);
            Draw(study, scene, a, b);
            if (picker == _study || picker == _case || picker == _metric) _values.ScrollToHome();
            _facts.ScrollToHome();
        }
        finally { _binding = false; }
    }

    private static string Number(decimal? value, int digits, bool signed = false)
    {
        if (value is not decimal amount) return "—";
        var rounded = decimal.Round(amount, digits, MidpointRounding.AwayFromZero);
        string format = rounded == 0 && amount != 0 ? "0.############" : "N" + digits;
        return (signed && amount > 0 ? "+" : "") +
            (rounded == 0 ? amount : rounded).ToString(format, CultureInfo.InvariantCulture);
    }

    private void Draw(ResearchLab.Study study, ResearchLab.Scenario scene, int a, int b)
    {
        _rows.Children.Clear();
        if (_metric.IsVisible) DrawBars(scene, scene.Rows[_metric.SelectedIndex]);
        else foreach (var row in scene.Rows)
        {
            bool main = _rows.Children.Count == 0;
            var line = Line();
            line.MinHeight = main ? UiScale.Field : UiScale.DenseRow;
            var item = Label(row.Label + " · " + row.Unit, UiScale.Body, main ? "TextPrimaryBrush" : "TextSecondaryBrush");
            Place(line, item, 0);
            foreach ((int col, decimal? value) in new[] { (1, row.Values[a]), (2, row.Values[b]), (3, row.Difference(a, b)) })
            {
                string text = Number(value, row.Digits, col == 3);
                if (col == 3 && row.Unit == "%" && value.HasValue) text += " 个百分点";
                var number = Label(text, main ? UiScale.Heading : UiScale.Body,
                    col == 3 && main ? "AccentBlueTextBrush" : "TextPrimaryBrush");
                number.Classes.Add("mono");
                number.TextAlignment = TextAlignment.Right;
                if (main) number.FontWeight = FontWeight.SemiBold;
                Place(line, number, col);
            }
            _rows.Children.Add(new Border
            {
                Child = line, Padding = new Thickness(UiScale.Inset, UiScale.Fine),
                [!BackgroundProperty] = UiFactory.DynRes(main ? "SurfaceSelectedBrush" :
                    _rows.Children.Count % 2 == 0 ? "SurfaceBarBrush" : "SurfacePageBrush")
            });
        }
        _status.Text = study.Status switch
        {
            "observing" => "观察中", "rejected" => "未通过", "insufficient" => "资料不足",
            "isolated" => "已隔离", _ => "仅供比较"
        };
        _detail.Children.Clear();
        _detail.Children.Add(Label(study.Finding, UiScale.Label));
        Section(scene.Period, scene.Note);
        Section("判断范围", study.Limit);
        Section("数据来源", study.Source);
        if (_metric.IsVisible)
        {
            if (scene.Rows[_metric.SelectedIndex].Values.Any(v => v is null))
                _detail.Children.Add(Label("— 表示缺少依据或不适用。", UiScale.Caption, "TextSecondaryBrush"));
            return;
        }
        var formulas = scene.Rows.Where(x => x.Sum != null).Select(row =>
        {
            string terms = string.Join(" ", row.Sum!.Select((term, i) =>
                (term < 0 ? "− " : i == 0 ? "" : "+ ") + scene.Rows[Math.Abs(term) - 1].Label));
            string Result(int i)
            {
                decimal? sum = row.Recalculate(scene.Rows, i);
                string total = Number(sum, row.Digits);
                return total == Number(row.Values[i], row.Digits) ? total :
                    $"{total}（与表中原值有尾差 {(sum - row.Values[i])?.ToString("+0.############;-0.############;0", CultureInfo.InvariantCulture)}）";
            }
            return $"{row.Label} = {terms}\n左 {Result(a)}　右 {Result(b)} {row.Unit}";
        }).ToArray();
        if (formulas.Length > 0) Section("按原始精度复算", string.Join("\n\n", formulas));
        if (scene.Rows.Any(x => x.Values[a] == null || x.Values[b] == null))
            _detail.Children.Add(Label("— 表示缺少依据或不适用。", UiScale.Caption, "TextSecondaryBrush"));
    }

    private void DrawBars(ResearchLab.Scenario scene, ResearchLab.Metric row)
    {
        decimal min = Math.Min(0, row.Values.Min() ?? 0);
        decimal max = Math.Max(0, row.Values.Max() ?? 0);
        for (int i = 0; i < scene.Columns.Length; i++)
        {
            var line = new Grid
            {
                ColumnDefinitions = new("1.25*,2*,*"), ColumnSpacing = UiScale.Gap,
                MinHeight = UiScale.Field, Margin = UiScale.FieldPadding
            };
            Place(line, Label(scene.Columns[i]), 0);
            var value = row.Values[i];
            var number = Label(Number(value, row.Digits));
            number.Classes.Add("mono");
            number.TextAlignment = TextAlignment.Right;
            Place(line, number, 2);
            if (value is decimal v && max > min)
            {
                var plot = new Grid { Height = UiScale.Section, VerticalAlignment = VerticalAlignment.Center };
                void Part(decimal length) => plot.ColumnDefinitions.Add(new ColumnDefinition((double)length, GridUnitType.Star));
                Part(Math.Min(v, 0) - min);
                Part(Math.Max(-v, 0));
                plot.ColumnDefinitions.Add(new ColumnDefinition(UiScale.Fine, GridUnitType.Pixel));
                Part(Math.Max(v, 0));
                Part(max - Math.Max(v, 0));
                Place(plot, new Border { [!BackgroundProperty] = UiFactory.DynRes("TextSecondaryBrush") }, 2);
                if (v != 0)
                    Place(plot, new Border
                    {
                        Height = UiScale.Gap, VerticalAlignment = VerticalAlignment.Center,
                        [!BackgroundProperty] = UiFactory.DynRes("AccentBlueTextBrush")
                    }, v < 0 ? 1 : 3);
                Place(line, plot, 1);
            }
            _rows.Children.Add(line);
        }
    }

    private void Section(string heading, string text)
    {
        var group = new StackPanel { Spacing = UiScale.Unit };
        var title = Label(heading, UiScale.Body);
        title.FontWeight = FontWeight.SemiBold;
        group.Children.Add(title);
        group.Children.Add(Label(text, UiScale.Body, "TextSecondaryBrush"));
        _detail.Children.Add(group);
    }
}

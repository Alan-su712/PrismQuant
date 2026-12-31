using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 独立定制的 Win11 毛玻璃日历日期选择器：
/// - 告别手输 YYYY-MM-DD 与原生难用控件
/// - 支持年月翻页、7 列月历点击选中、今日高亮、清空，以及快捷回测区间触发
/// </summary>
public sealed class PrismDatePicker : UserControl
{
    private readonly Button _triggerBtn;
    private readonly TextBlock _valTxt;
    private readonly Flyout _flyout;
    private readonly TextBlock _monthTitle = new() { FontSize = UiScale.Body, FontWeight = FontWeight.SemiBold, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock[] _weekLabels = new TextBlock[7];
    private readonly Grid _daysGrid = new();
    private Border? _popupCard;

    private DateTime? _selectedDate;
    private DateTime _displayMonth = new(DateTime.Today.Year, DateTime.Today.Month, 1);
    private readonly string _placeholder;

    public event Action<DateTime?>? DateChanged;

    public DateTime? SelectedDate
    {
        get => _selectedDate;
        set
        {
            _selectedDate = value?.Date;
            if (_selectedDate.HasValue)
                _displayMonth = new DateTime(_selectedDate.Value.Year, _selectedDate.Value.Month, 1);
            SyncLabel();
        }
    }

    public string IsoDateText => _selectedDate.HasValue ? _selectedDate.Value.ToString("yyyy-MM-dd") : "";

    public PrismDatePicker(string placeholder = "选择日期", double width = 126)
    {
        _placeholder = placeholder;
        _valTxt = new TextBlock
        {
            Text = placeholder,
            FontSize = UiScale.Caption,
            Classes = { "mono", "muted" },
            VerticalAlignment = VerticalAlignment.Center,
        };

        var btnSp = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Unit };
        var ico = UiFactory.MakeIcon("IconTimer", 12.5);
        ico.VerticalAlignment = VerticalAlignment.Center;
        Grid.SetColumn(_valTxt, 0);
        Grid.SetColumn(ico, 1);
        btnSp.Children.Add(_valTxt);
        btnSp.Children.Add(ico);

        _triggerBtn = new Button
        {
            Content = btnSp,
            Width = width,
            Height = UiScale.Control,
            Padding = new Thickness(9, 0, 8, 0),
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(1),
            HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        _triggerBtn.Bind(Button.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));
        _triggerBtn.Bind(Button.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));

        var cleanFlyoutTheme = new Avalonia.Styling.ControlTheme(typeof(FlyoutPresenter));
        cleanFlyoutTheme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BackgroundProperty, Brushes.Transparent));
        cleanFlyoutTheme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderBrushProperty, Brushes.Transparent));
        cleanFlyoutTheme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.BorderThicknessProperty, new Thickness(0)));
        cleanFlyoutTheme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.PaddingProperty, new Thickness(0)));
        cleanFlyoutTheme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.MinWidthProperty, 0.0));
        cleanFlyoutTheme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.MinHeightProperty, 0.0));
        cleanFlyoutTheme.Setters.Add(new Avalonia.Styling.Setter(FlyoutPresenter.CornerRadiusProperty, UiScale.Medium));

        _flyout = new Flyout
        {
            Placement = PlacementMode.BottomEdgeAlignedLeft,
            FlyoutPresenterTheme = cleanFlyoutTheme,
            Content = BuildPopupContent(),
        };
        _triggerBtn.Click += (_, _) =>
        {
            if (_selectedDate.HasValue)
                _displayMonth = new DateTime(_selectedDate.Value.Year, _selectedDate.Value.Month, 1);
            RebuildCalendar();
            if (_popupCard != null) LocaleService.ApplyToTree(_popupCard);
            _flyout.ShowAt(_triggerBtn);
        };
        _flyout.Opened += (_, _) =>
        {
            NativeWindowChrome.ApplyWin11PopupAcrylic(_popupCard);
        };

        Content = _triggerBtn;
    }

    private Control BuildPopupContent()
    {
        var navRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*,Auto,Auto"), ColumnSpacing = UiScale.Fine, Margin = new Thickness(0, 0, 0, 8) };
        Button NavBtn(string txt, Action act)
        {
            var b = new Button { Content = txt, Classes = { "ghost" }, Padding = new Thickness(6, 3), FontSize = UiScale.Caption, MinWidth = 26 };
            b.Click += (_, _) => { act(); RebuildCalendar(); };
            return b;
        }
        var bPrevY = NavBtn("«", () => _displayMonth = _displayMonth.AddYears(-1));
        var bPrevM = NavBtn("‹", () => _displayMonth = _displayMonth.AddMonths(-1));
        var bNextM = NavBtn("›", () => _displayMonth = _displayMonth.AddMonths(1));
        var bNextY = NavBtn("»", () => _displayMonth = _displayMonth.AddYears(1));
        Grid.SetColumn(bPrevY, 0); Grid.SetColumn(bPrevM, 1); Grid.SetColumn(_monthTitle, 2); Grid.SetColumn(bNextM, 3); Grid.SetColumn(bNextY, 4);
        navRow.Children.Add(bPrevY); navRow.Children.Add(bPrevM); navRow.Children.Add(_monthTitle); navRow.Children.Add(bNextM); navRow.Children.Add(bNextY);

        var weekRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,*,*,*,*,*,*"), Margin = new Thickness(0, 0, 0, 4) };
        string[] wds = ["日", "一", "二", "三", "四", "五", "六"];
        for (int i = 0; i < 7; i++)
        {
            var tb = new TextBlock { Text = wds[i], FontSize = UiScale.Micro, Classes = { "caption" }, HorizontalAlignment = HorizontalAlignment.Center };
            _weekLabels[i] = tb;
            Grid.SetColumn(tb, i);
            weekRow.Children.Add(tb);
        }

        for (int c = 0; c < 7; c++) _daysGrid.ColumnDefinitions.Add(new ColumnDefinition(1, GridUnitType.Star));
        for (int r = 0; r < 6; r++) _daysGrid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));

        var footRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), Margin = new Thickness(0, 8, 0, 0) };
        var bToday = new Button { Content = "今天", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
        bToday.Click += (_, _) => PickDate(DateTime.Today);
        var bClear = new Button { Content = "不限日期", Classes = { "ghost" }, Padding = new Thickness(9, 3), FontSize = UiScale.Caption };
        bClear.Click += (_, _) => PickDate(null);
        Grid.SetColumn(bToday, 0); Grid.SetColumn(bClear, 2);
        footRow.Children.Add(bToday); footRow.Children.Add(bClear);

        var root = new StackPanel { Width = 248 };
        root.Children.Add(navRow);
        root.Children.Add(weekRow);
        root.Children.Add(_daysGrid);
        root.Children.Add(footRow);

        var card = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(0),
            Padding = new Thickness(10, 10),
            Child = root,
        };
        card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfacePopupGlassBrush"));
        _popupCard = card;
        return card;
    }

    private void RebuildCalendar()
    {
        var culture = System.Globalization.CultureInfo.GetCultureInfo(LocaleService.CurrentLanguage);
        for (int i = 0; i < 7; i++)
            _weekLabels[i].Text = culture.DateTimeFormat.ShortestDayNames[i];
        _monthTitle.Text = _displayMonth.ToString("Y", culture);
        _daysGrid.Children.Clear();
        var first = new DateTime(_displayMonth.Year, _displayMonth.Month, 1);
        int startCol = (int)first.DayOfWeek;
        var cursor = first.AddDays(-startCol);
        var today = DateTime.Today;

        for (int r = 0; r < 6; r++)
        {
            for (int c = 0; c < 7; c++)
            {
                var d = cursor;
                bool inMonth = d.Month == _displayMonth.Month;
                bool isSel = _selectedDate.HasValue && _selectedDate.Value.Date == d.Date;
                bool isToday = d.Date == today;

                var b = new Button
                {
                    Content = d.Day.ToString(),
                    Height = UiScale.DenseRow,
                    Padding = new Thickness(0),
                    Margin = new Thickness(1.5),
                    CornerRadius = UiScale.Medium,
                    FontSize = UiScale.Caption,
                    HorizontalAlignment = HorizontalAlignment.Stretch,
                    HorizontalContentAlignment = HorizontalAlignment.Center,
                    VerticalContentAlignment = VerticalAlignment.Center,
                    BorderThickness = new Thickness(isToday && !isSel ? 1 : 0),
                    Cursor = new Cursor(StandardCursorType.Hand),
                };
                if (isSel)
                {
                    b.Background = UiFactory.ResBrush("AccentBlueBrush", "#3B82F6");
                    b.Foreground = Brushes.White;
                    b.FontWeight = FontWeight.SemiBold;
                }
                else
                {
                    b.Background = Brushes.Transparent;
                    b.Foreground = inMonth
                        ? UiFactory.ResBrush("TextPrimaryBrush", "#F3F3F5")
                        : UiFactory.ResBrush("TextMutedBrush", "#71717A");
                    if (isToday) b.BorderBrush = UiFactory.ResBrush("AccentBlueBrush", "#3B82F6");
                }
                b.Click += (_, _) => PickDate(d);
                Grid.SetRow(b, r); Grid.SetColumn(b, c);
                _daysGrid.Children.Add(b);
                cursor = cursor.AddDays(1);
            }
        }
    }

    private void PickDate(DateTime? dt)
    {
        _selectedDate = dt?.Date;
        SyncLabel();
        _flyout.Hide();
        DateChanged?.Invoke(_selectedDate);
    }

    private void SyncLabel()
    {
        if (_selectedDate.HasValue)
        {
            _valTxt.Text = _selectedDate.Value.ToString("yyyy-MM-dd");
            if (_valTxt.Classes.Contains("muted")) _valTxt.Classes.Remove("muted");
        }
        else
        {
            _valTxt.Text = LocaleService.Tr(_placeholder);
            if (!_valTxt.Classes.Contains("muted")) _valTxt.Classes.Add("muted");
        }
    }
}

using Avalonia;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>页内导航。窄窗允许整项换行，方向键只在同一组内切换。</summary>
internal sealed class WorkspaceTabs : Border
{
    private readonly Dictionary<string, Button> _buttons = [];
    private readonly SaltRegion _salt;
    private Button? _current;
    private readonly TranslateTransform _offset = new();
    private readonly Border _selection = new()
    {
        HorizontalAlignment = HorizontalAlignment.Left,
        VerticalAlignment = VerticalAlignment.Top, IsHitTestVisible = false, CornerRadius = UiScale.Medium,
        Child = new Border
        {
            Height = UiScale.Fine, VerticalAlignment = VerticalAlignment.Bottom, Margin = new Thickness(UiScale.Gap, 0),
            [!BackgroundProperty] = UiFactory.DynRes("AccentBlueBrush"),
        },
    };

    public WorkspaceTabs((string Key, string Name)[] pages, string selected, Action<string> navigate)
        : this(pages, selected, navigate, null) { }

    internal WorkspaceTabs((string Key, string Name)[] pages, string selected, Action<string> navigate, string[]? icons)
    {
        CornerRadius = UiScale.Medium;
        ClipToBounds = true;
        Padding = new Thickness(UiScale.Unit);
        var strip = new WrapPanel { Orientation = Orientation.Horizontal };
        _salt = new SaltRegion(strip, "tabs") { HasMovingIndicator = true, NativeGlyphs = icons != null };
        foreach (var (key, label) in pages)
        {
            var button = new Button
            {
                Content = label, Classes = { "workspace-tab" }, BorderBrush = Brushes.Transparent,
                MinHeight = UiScale.Tab, Margin = new Thickness(0, 0, UiScale.Unit, 0), FontWeight = FontWeight.SemiBold,
            };
            if (icons != null)
            {
                var icon = UiFactory.MakeIcon(icons[_buttons.Count], UiScale.ItemIcon);
                icon.IsVisible = false;
                button.Content = new StackPanel
                {
                    Orientation = Orientation.Horizontal, Spacing = UiScale.Gap,
                    Children = { icon, new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center } }
                };
            }
            AutomationProperties.SetName(button, label);
            _salt.Bind(button, () => navigate(key), icons?[_buttons.Count] ?? "");
            button.KeyDown += (_, e) =>
            {
                var move = _salt.Vertical ? e.Key switch { Key.Down => Key.Right, Key.Up => Key.Left, _ => e.Key } : e.Key;
                if (move is not (Key.Left or Key.Right or Key.Home or Key.End) || e.KeyModifiers != KeyModifiers.None) return;
                e.Handled = true;
                int index = strip.Children.IndexOf(button);
                int next = move switch
                {
                    Key.Home => 0,
                    Key.End => pages.Length - 1,
                    Key.Left => (index + pages.Length - 1) % pages.Length,
                    _ => (index + 1) % pages.Length,
                };
                strip.Children[next].Focus(NavigationMethod.Directional);
                navigate(pages[next].Key);
            };
            _buttons.Add(key, button);
            strip.Children.Add(button);
        }
        _selection.RenderTransform = _offset;
        Child = new Grid { Children = { _selection, _salt } };
        Select(selected);
    }

    internal void SetSidebar(bool vertical)
    {
        if (vertical == _salt.Vertical) return;
        _salt.Vertical = vertical;
        _selection.Child!.IsVisible = !vertical;
        _selection.Background = vertical ? ThemeInk.SurfaceSelectedBrush : null;
        Width = vertical ? UiScale.SettingsRail : double.NaN;
        foreach (var b in _buttons.Values)
        {
            if (b.Content is StackPanel row) row.Children[0].IsVisible = vertical;
            b.Width = vertical ? UiScale.SettingsRail - 2 * UiScale.Gap : double.NaN;
            b.HorizontalContentAlignment = vertical ? HorizontalAlignment.Left : HorizontalAlignment.Center;
        }
        _salt.Refresh();
    }

    internal Button Item(string key) => _buttons[key];

    internal static WorkspaceTabs Markets(bool crypto, Action<bool> select, out Button stocks, out Button coins)
    {
        var tabs = new WorkspaceTabs([("stocks", "美股"), ("crypto", "加密")],
            crypto ? "crypto" : "stocks", key => select(key == "crypto"));
        stocks = tabs.Item("stocks");
        coins = tabs.Item("crypto");
        return tabs;
    }

    internal int Direction { get; private set; } = 1;
    private Rect _destination;
    protected override Size ArrangeOverride(Size finalSize)
    {
        var result = base.ArrangeOverride(finalSize);
        PlaceSelection(false);
        return result;
    }

    private void PlaceSelection(bool animate)
    {
        if (_current == null || _current.Bounds.Width <= 0) return;
        var bounds = _current.Bounds;
        if (_destination == bounds) return;
        _destination = bounds;
        double x = _offset.X, y = _offset.Y, width = _selection.Width;
        bool slide = animate && double.IsFinite(width) && (_salt.Vertical || bounds.Y == y);
        _selection.Height = bounds.Height;
        _ = MotionEngine.Transition(_selection, slide ? 270 : 0, p =>
        {
            _offset.X = x + (bounds.X - x) * p;
            _offset.Y = y + (bounds.Y - y) * p;
            _selection.Width = slide ? width + (bounds.Width - width) * p : bounds.Width;
        }, fromFirstFrame: true);
    }

    public void Select(string key)
    {
        if (!_buttons.TryGetValue(key, out var next) || next == _current) return;
        if (_current != null && next.Parent is WrapPanel strip)
            Direction = strip.Children.IndexOf(next) < strip.Children.IndexOf(_current) ? -1 : 1;
        _current = next;
        _salt.Refresh();
        PlaceSelection(true);
        foreach (var (id, button) in _buttons)
        {
            button.Classes.Set("current", id == key);
            if (id == key) button.Background = Brushes.Transparent;
            else button.ClearValue(BackgroundProperty);
            button.IsTabStop = id == key;
        }
    }
}

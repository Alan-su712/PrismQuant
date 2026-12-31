using System.Text.Json;
using Avalonia;
using Avalonia.Automation;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

// 仅指示节点的自动下单授权。点击始终打开核对窗口。
internal sealed class ExecutionModeButton : Button
{
    private readonly Border _knob = new()
    {
        Width = 10, Height = 10, CornerRadius = UiScale.Small, Background = Brushes.White,
    };
    private readonly Border _track = new()
    {
        Width = 26, Height = 14, CornerRadius = UiScale.Medium, Padding = new Thickness(2, 0),
        VerticalAlignment = VerticalAlignment.Center,
    };
    private readonly TextBlock _label = new() { FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };

    public ExecutionModeButton(WorkstationHost host)
    {
        Name = "ExecutionMode";
        Background = Brushes.Transparent;
        Classes.Add("ghost");
        Padding = new Thickness(8, 3);
        _track.Child = _knob;
        Content = new StackPanel
        {
            Orientation = Orientation.Horizontal, Spacing = UiScale.Gap, Background = Brushes.Transparent,
            Children = { _label, _track },
        };
        Click += (_, _) => host.OpenExecutionModeAction?.Invoke();
        Update(default);
    }

    public void Update(JsonElement config)
    {
        string venue = config.GetStr("venue");
        var automatic = ExecutionAuthorization.Flag(config, "live_auto_trade_enabled");
        bool? enabled = (config.GetStr("execution_mode"), automatic) switch
        {
            ("live", true) when venue.Length > 0 => true,
            ("paper", false) when venue.Length > 0 => false,
            _ => null,
        };
        string state = enabled switch { true => "已授权", false => "已关闭", _ => "待核对" };
        _label.Text = enabled switch { true => "量化实盘已授权", false => "量化实盘", _ => "量化实盘待核" };
        _knob.HorizontalAlignment = enabled == true ? HorizontalAlignment.Right : HorizontalAlignment.Left;
        _track.IsVisible = enabled != null;
        _track.Background = enabled == true ? Brush.Parse("#D84439") : Brush.Parse("#717B89");
        string prefix = enabled == null ? "" : MarketChannel.VenueName(venue) + "  ·  ";
        AutomationProperties.SetName(this, $"量化实盘，{prefix}{state}");
        ToolTip.SetTip(this, $"{prefix}量化实盘{state}。点击核对权限、资金上限或切回模拟。");
    }
}

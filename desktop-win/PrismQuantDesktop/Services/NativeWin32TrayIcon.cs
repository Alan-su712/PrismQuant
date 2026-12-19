using System.IO;
using System.Threading;
using Avalonia.Threading;
using WinForms = System.Windows.Forms;
using Drawing = System.Drawing;

namespace PrismQuantDesktop.Services;

/// <summary>
/// Windows 11 原生系统托盘管理器（基于 .NET Windows Desktop 官方 System.Windows.Forms.NotifyIcon + 独立 STA 消息循环）：
/// - 启动瞬间即挂载托盘图标，无需等待登录完成，100% 在 Windows 11 任务栏/折叠托盘区真实可见
/// - 支持左键单击/双击恢复主窗口、右键原生菜单（显示/盯盘条/拉起引擎/紧急停止/彻底退出）、原生系统气泡通知
/// - 彻底退出时安全释放图标与 STA 消息泵，绝不残留幽灵图标
/// </summary>
public sealed class NativeWin32TrayIcon : IDisposable
{
    private readonly Action _onShow;
    private readonly Action _onToggleTicker;
    private readonly Action _onRestartBackend;
    private readonly Action _onKill;
    private readonly Action _onExit;

    private readonly Thread _staThread;
    private WinForms.ApplicationContext? _appCtx;
    private WinForms.NotifyIcon? _notifyIcon;
    private WinForms.ContextMenuStrip? _menu;
    private Drawing.Icon? _icon;
    private WinForms.ToolStripMenuItem? _miShow;
    private WinForms.ToolStripMenuItem? _miTicker;
    private WinForms.ToolStripMenuItem? _miRestart;
    private WinForms.ToolStripMenuItem? _miKill;
    private WinForms.ToolStripMenuItem? _miExit;
    private volatile bool _disposed;
    private string _tooltip = "PrismQuant · Institutional Quant Terminal";

    public NativeWin32TrayIcon(
        Action onShow,
        Action onToggleTicker,
        Action onRestartBackend,
        Action onKill,
        Action onExit)
    {
        _onShow = onShow;
        _onToggleTicker = onToggleTicker;
        _onRestartBackend = onRestartBackend;
        _onKill = onKill;
        _onExit = onExit;

        _staThread = new Thread(RunTrayLoop)
        {
            IsBackground = true,
            Name = "PrismQuantNotifyIconSTA",
        };
        _staThread.SetApartmentState(ApartmentState.STA);
        _staThread.Start();
    }

    private void RunTrayLoop()
    {
        try
        {
            _icon = LoadBestIcon();
            _menu = new WinForms.ContextMenuStrip();

            _miShow = new WinForms.ToolStripMenuItem(LocaleService.T("显示 PrismQuant 终端", "Show PrismQuant"));
            _miShow.Click += (_, _) => Dispatcher.UIThread.Post(_onShow);

            _miTicker = new WinForms.ToolStripMenuItem(LocaleService.T("开启 / 隐藏迷你悬浮盯盘条", "Toggle Mini Ticker"));
            _miTicker.Click += (_, _) => Dispatcher.UIThread.Post(_onToggleTicker);

            _miRestart = new WinForms.ToolStripMenuItem(LocaleService.T("拉起 / 重启本地全栈引擎", "Start / Restart Full-Stack Engine"));
            _miRestart.Click += (_, _) => Dispatcher.UIThread.Post(_onRestartBackend);

            _miKill = new WinForms.ToolStripMenuItem(LocaleService.T("紧急停止全部交易", "Emergency Stop All Trading"));
            _miKill.Click += (_, _) => Dispatcher.UIThread.Post(_onKill);

            _miExit = new WinForms.ToolStripMenuItem(LocaleService.T("彻底退出 PrismQuant", "Exit PrismQuant"));
            _miExit.Click += (_, _) => Dispatcher.UIThread.Post(_onExit);

            _menu.Items.Add(_miShow);
            _menu.Items.Add(_miTicker);
            _menu.Items.Add(_miRestart);
            _menu.Items.Add(new WinForms.ToolStripSeparator());
            _menu.Items.Add(_miKill);
            _menu.Items.Add(new WinForms.ToolStripSeparator());
            _menu.Items.Add(_miExit);

            _notifyIcon = new WinForms.NotifyIcon
            {
                Icon = _icon ?? Drawing.SystemIcons.Application,
                Text = TrimTooltip(_tooltip),
                ContextMenuStrip = _menu,
                Visible = true,
            };
            _notifyIcon.MouseClick += (_, e) =>
            {
                if (e.Button == WinForms.MouseButtons.Left)
                    Dispatcher.UIThread.Post(_onShow);
            };
            _notifyIcon.DoubleClick += (_, _) => Dispatcher.UIThread.Post(_onShow);

            DesktopPaths.AppendRotatingLog(
                "tray_status.log",
                $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] NotifyIcon mounted: Visible={_notifyIcon.Visible}, CustomIcon={_icon != null}, BaseDir={AppContext.BaseDirectory}\n");

            _appCtx = new WinForms.ApplicationContext();
            WinForms.Application.Run(_appCtx);
        }
        catch (Exception ex)
        {
            App.LogCrash("NativeWin32TrayIcon", ex);
        }
        finally
        {
            CleanupOnThread();
        }
    }

    private static Drawing.Icon? LoadBestIcon()
    {
        string[] candidates =
        [
            Path.Combine(AppContext.BaseDirectory, "Assets", "app.ico"),
            Path.Combine(AppContext.BaseDirectory, "app.ico"),
        ];
        foreach (string path in candidates)
        {
            if (File.Exists(path))
            {
                try { return new Drawing.Icon(path); } catch { }
            }
        }
        try
        {
            string? exe = Environment.ProcessPath;
            if (!string.IsNullOrEmpty(exe) && File.Exists(exe))
                return Drawing.Icon.ExtractAssociatedIcon(exe);
        }
        catch { }
        return null;
    }

    private static string TrimTooltip(string s)
    {
        string clean = string.IsNullOrWhiteSpace(s) ? "PrismQuant" : s.Trim();
        // WinForms NotifyIcon.Text 上限 63 字符，超长会直接抛 ArgumentOutOfRangeException!
        return clean.Length <= 63 ? clean : clean[..63];
    }

    public void UpdateTooltip(string tooltip)
    {
        _tooltip = TrimTooltip(tooltip);
        RunOnTrayUi(() =>
        {
            if (_notifyIcon != null) _notifyIcon.Text = _tooltip;
            if (_miShow != null) _miShow.Text = LocaleService.T("显示 PrismQuant 终端", "Show PrismQuant");
            if (_miTicker != null) _miTicker.Text = LocaleService.T("开启 / 隐藏迷你悬浮盯盘条", "Toggle Mini Ticker");
            if (_miRestart != null) _miRestart.Text = LocaleService.T("拉起 / 重启本地全栈引擎", "Start / Restart Full-Stack Engine");
            if (_miKill != null) _miKill.Text = LocaleService.T("紧急停止全部交易", "Emergency Stop All Trading");
            if (_miExit != null) _miExit.Text = LocaleService.T("彻底退出 PrismQuant", "Exit PrismQuant");
        });
    }

    public void ShowBalloon(string title, string message)
    {
        RunOnTrayUi(() =>
        {
            if (_notifyIcon != null && _notifyIcon.Visible)
            {
                _notifyIcon.ShowBalloonTip(3500, title, message, WinForms.ToolTipIcon.Info);
            }
        });
    }

    private void RunOnTrayUi(Action action)
    {
        if (_disposed) return;
        try
        {
            var menu = _menu;
            if (menu != null && !menu.IsDisposed && menu.IsHandleCreated)
            {
                menu.BeginInvoke(action);
                return;
            }
            // ContextMenuStrip 句柄未创建时，直接用 SynchronizationContext 或安全直接赋值
            action();
        }
        catch { }
    }

    private void CleanupOnThread()
    {
        try
        {
            if (_notifyIcon != null)
            {
                _notifyIcon.Visible = false;
                _notifyIcon.Dispose();
                _notifyIcon = null;
            }
        }
        catch { }
        try { _menu?.Dispose(); _menu = null; } catch { }
        try { _icon?.Dispose(); _icon = null; } catch { }
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        try
        {
            if (_appCtx != null)
                _appCtx.ExitThread();
        }
        catch { }
        try
        {
            if (_notifyIcon != null)
                _notifyIcon.Visible = false;
        }
        catch { }
    }
}

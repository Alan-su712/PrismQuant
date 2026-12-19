using System.Runtime.InteropServices;
using System.Threading;
using Avalonia.Threading;
using WinForms = System.Windows.Forms;

namespace PrismQuantDesktop.Services;

/// <summary>
/// Windows 系统级全局热键监听引擎（即使 PrismQuant 最小化到系统托盘或在浏览器/游戏中也能一键呼出）：
/// - Alt + Space     ：呼出 / 收起 Lumen Spotlight 全局悬浮量子指令台
/// - Ctrl + Shift + H：隐身老板键（一键瞬间隐藏或恢复主窗 + 悬浮盯盘条 + 全部独立副窗）
/// </summary>
public sealed class GlobalHotkeyService : IDisposable
{
    private const int WM_HOTKEY = 0x0312;
    private const uint MOD_ALT = 0x0001;
    private const uint MOD_CONTROL = 0x0002;
    private const uint MOD_SHIFT = 0x0004;
    private const uint MOD_NOREPEAT = 0x4000;

    private const uint VK_SPACE = 0x20;
    private const uint VK_H = 0x48;

    private const int ID_SPOTLIGHT = 9001;
    private const int ID_BOSS_KEY = 9002;

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool RegisterHotKey(IntPtr hWnd, int id, uint fsModifiers, uint vk);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool UnregisterHotKey(IntPtr hWnd, int id);

    private sealed class HotkeyWindow : WinForms.NativeWindow
    {
        private readonly Action _onSpotlight;
        private readonly Action _onBossKey;

        public HotkeyWindow(Action onSpotlight, Action onBossKey)
        {
            _onSpotlight = onSpotlight;
            _onBossKey = onBossKey;
            CreateHandle(new WinForms.CreateParams { Caption = "PrismQuantGlobalHotkeySink" });
            RegisterHotKey(Handle, ID_SPOTLIGHT, MOD_ALT | MOD_NOREPEAT, VK_SPACE);
            RegisterHotKey(Handle, ID_BOSS_KEY, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, VK_H);
        }

        protected override void WndProc(ref WinForms.Message m)
        {
            if (m.Msg == WM_HOTKEY)
            {
                int id = m.WParam.ToInt32();
                if (id == ID_SPOTLIGHT) Dispatcher.UIThread.Post(_onSpotlight);
                else if (id == ID_BOSS_KEY) Dispatcher.UIThread.Post(_onBossKey);
                return;
            }
            base.WndProc(ref m);
        }

        public void Cleanup()
        {
            if (Handle != IntPtr.Zero)
            {
                try { UnregisterHotKey(Handle, ID_SPOTLIGHT); } catch { }
                try { UnregisterHotKey(Handle, ID_BOSS_KEY); } catch { }
                try { DestroyHandle(); } catch { }
            }
        }
    }

    private readonly Thread _thread;
    private WinForms.ApplicationContext? _ctx;
    private HotkeyWindow? _win;
    private volatile bool _disposed;

    public GlobalHotkeyService(Action onSpotlight, Action onBossKey)
    {
        _thread = new Thread(() =>
        {
            try
            {
                _win = new HotkeyWindow(onSpotlight, onBossKey);
                _ctx = new WinForms.ApplicationContext();
                WinForms.Application.Run(_ctx);
            }
            catch (Exception ex)
            {
                App.LogCrash("GlobalHotkeyService", ex);
            }
            finally
            {
                try { _win?.Cleanup(); } catch { }
            }
        })
        {
            IsBackground = true,
            Name = "PrismQuantGlobalHotkeys",
        };
        _thread.SetApartmentState(ApartmentState.STA);
        _thread.Start();
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        try { _ctx?.ExitThread(); } catch { }
    }
}

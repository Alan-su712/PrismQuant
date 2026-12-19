using Avalonia.Controls;
using Avalonia.Media;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 模态弹窗聚焦暗幕宿主（纯 GPU 轻量化暗幕，避免对 4K Skia 画布叠加全屏 BlurEffect 导致渲染栈溢出或卡顿）。
/// </summary>
public static class ModalBlurHost
{
    private static Window? _owner;
    private static Control? _blurTarget;
    private static Border? _scrimOverlay;
    private static Func<bool>? _isDarkProvider;
    private static int _depth;

    public static void Register(Window owner, Control blurTarget, Border scrimOverlay, Func<bool> isDarkProvider)
    {
        _owner = owner;
        _blurTarget = blurTarget;
        _scrimOverlay = scrimOverlay;
        _isDarkProvider = isDarkProvider;
    }

    public static Window? MainOwner => _owner;

    public static async Task<TResult?> ShowDialogWithBlurAsync<TResult>(Window dialog, Window? explicitOwner = null)
    {
        var hostWin = explicitOwner ?? _owner;
        EnterBlur();
        try
        {
            if (hostWin != null && hostWin.IsVisible)
                return await dialog.ShowDialog<TResult?>(hostWin);
            var tcs = new TaskCompletionSource<TResult?>();
            dialog.Closed += (_, _) => tcs.TrySetResult(default);
            dialog.Show();
            return await tcs.Task;
        }
        finally
        {
            ExitBlur();
        }
    }

    public static async Task ShowDialogWithBlurAsync(Window dialog, Window? explicitOwner = null)
    {
        var hostWin = explicitOwner ?? _owner;
        EnterBlur();
        try
        {
            if (hostWin != null && hostWin.IsVisible)
                await dialog.ShowDialog(hostWin);
            else
                dialog.Show();
        }
        finally
        {
            ExitBlur();
        }
    }

    private static void EnterBlur()
    {
        _depth++;
        if (_depth != 1) return;

        // 严禁对包含自定义 SKCanvas 的整窗根容器施加 BlurEffect（4K 下会耗尽渲染线程栈防护页），
        // 改为纯 GPU 合成暗幕 + 弹窗原生 Win11 DWM 亚克力毛玻璃，0 卡顿、0 栈溢出！
        if (_scrimOverlay != null)
        {
            bool dark = _isDarkProvider?.Invoke() ?? true;
            _scrimOverlay.Background = new SolidColorBrush(dark
                ? Color.FromArgb(0x78, 0x05, 0x07, 0x0D)
                : Color.FromArgb(0x46, 0x0F, 0x17, 0x2A));
            _scrimOverlay.IsVisible = true;
            _scrimOverlay.Opacity = 1.0;
        }
    }

    private static void ExitBlur()
    {
        _depth = Math.Max(0, _depth - 1);
        if (_depth != 0) return;

        if (_blurTarget != null)
            _blurTarget.Effect = null;

        if (_scrimOverlay != null)
        {
            _scrimOverlay.Opacity = 0.0;
            _scrimOverlay.IsVisible = false;
        }
    }
}

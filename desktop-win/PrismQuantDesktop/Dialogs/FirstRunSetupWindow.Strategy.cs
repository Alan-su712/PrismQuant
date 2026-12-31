using System.IO;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using Avalonia.VisualTree;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Dialogs;

public sealed partial class FirstRunSetupWindow
{
    internal WorkstationHost? PreviewHost { get; init; }

    private Control StrategyFile()
    {
        var api = _api ?? PreviewHost?.Api;
        var pick = new Button { Content = "选择策略文件", Tag = "strategy-pick" };
        var check = new Button { Content = "检查源码", IsEnabled = false };
        var add = new Button { Content = Preview ? "退出引导并确认导入" : "确认导入", IsVisible = false, Classes = { "primary" } };
        var info = new TextBlock { FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap };
        var panel = new StackPanel { Spacing = UiScale.Gap, Children =
        {
            new WrapPanel { ItemSpacing = UiScale.Gap, LineSpacing = UiScale.Gap, Children = { pick, check, add } }, info,
            new TextBlock { Text = "过拟合评估需在研究台使用样本外回测数据。", FontSize = UiScale.Caption, TextWrapping = TextWrapping.Wrap }
        }};
        if (api == null || !Uri.TryCreate(api.BaseUrl, UriKind.Absolute, out var node) ||
            !node.IsLoopback && node.Scheme != Uri.UriSchemeHttps)
        {
            pick.IsEnabled = false;
            info.Text = "检查源码需要本机或加密连接。";
            return panel;
        }

        long session = DesktopCacheService.SessionVersion;
        string address = api.BaseUrl;
        bool Current() => panel.IsAttachedToVisualTree() && IsVisible && !_busy && api.BaseUrl == address &&
            session == DesktopCacheService.SessionVersion && PreviewHost?.PrivacyMasked != true;
        string filename = "", code = "", target = "";
        info.Text = $"选择 .py 文件（最多 256 KB）。检查时将源码发送到 {node.Authority}，请勿包含凭据。";
        pick.Click += async (_, _) =>
        {
            if (!Current()) return;
            pick.IsEnabled = check.IsEnabled = add.IsVisible = false;
            try
            {
                var files = await StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
                {
                    Title = "选择策略文件", FileTypeFilter = [new FilePickerFileType("Python") { Patterns = ["*.py"] }]
                });
                if (!Current()) return;
                if (files.Count != 1 || !files[0].Name.EndsWith(".py", StringComparison.OrdinalIgnoreCase))
                { info.Text = "请选择 .py 文件"; return; }
                await using var stream = await files[0].OpenReadAsync();
                if (!stream.CanSeek || stream.Length > StrategyCatalog.MaxBytes)
                { info.Text = "文件不能超过 256 KB。"; return; }
                using var reader = new StreamReader(stream);
                code = await reader.ReadToEndAsync();
                if (!Current()) return;
                filename = files[0].Name;
                info.Text = $"{filename} · 发送至 {node.Authority} 检查语法、安全和未来函数，不执行或保存源码。请勿包含凭据。";
                check.IsEnabled = true;
            }
            catch (Exception) { info.Text = "无法读取所选文件。"; }
            finally { pick.IsEnabled = true; }
        };
        check.Click += async (_, _) =>
        {
            if (!Current()) return;
            pick.IsEnabled = check.IsEnabled = add.IsVisible = false;
            info.Text = "正在检查源码…";
            var reply = await api.PostAsync("/api/strategies/custom/check", new { filename, code }, suppressAuthEvent: true);
            if (!Current()) return;
            pick.IsEnabled = check.IsEnabled = true;
            var data = reply.Data;
            target = data.GetStr("file");
            var checks = data.GetArr("checks");
            if (!reply.Ok || checks.Count != 5 || target.Length == 0)
            { info.Text = "节点未返回完整检查报告，请检查连接和引擎版本。"; return; }
            if (!MarketChannel.Confirmed(data, "ok") || checks.Any(item => item.GetStr("status") != "passed"))
            {
                info.Text = "检查未通过\n" + string.Join("\n", data.GetArr("violations").Take(3)
                    .Select(v => $"第 {v.GetNum("line")} 行 · {v.GetStr("message")}"));
                return;
            }
            info.Text = $"五项静态检查通过。导入将在 {node.Authority} 试加载 {target}，会覆盖同名文件。仅导入可信源码。";
            add.IsVisible = true;
        };
        add.Click += async (_, _) =>
        {
            if (!Current()) return;
            if (PreviewHost is { } host)
            {
                Close();
                await StrategyCatalog.UploadAsync(host, filename, code, () => host.OwnerWindow.IsVisible &&
                    session == DesktopCacheService.SessionVersion && api.BaseUrl == address);
                return;
            }
            pick.IsEnabled = check.IsEnabled = add.IsVisible = false;
            info.Text = "正在执行沙箱检查…";
            ApiResult reply;
            _busy = true;
            _guide.SetBusy(true);
            try
            {
                reply = await api.PostAsync("/api/strategies/custom/upload", new { filename, code }, suppressAuthEvent: true);
            }
            finally
            {
                _busy = false;
                _guide.SetBusy(false);
            }
            if (!Current()) return;
            pick.IsEnabled = true;
            var result = reply.Data;
            info.Text = reply.Ok && MarketChannel.Confirmed(result, "ok") && result.GetStr("file") == target &&
                result.GetObj("strategy").GetStr("id").Length > 0
                ? $"已通过沙箱检查并导入 {target}，未启用。"
                : "未核实导入结果，请检查策略目录和沙箱报告。";
        };
        return panel;
    }
}

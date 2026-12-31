using System.Text.Json;
using Avalonia.Controls;
using Avalonia.Input;
using PrismQuantDesktop.Controls;
using Avalonia.VisualTree;
using PrismQuantDesktop.Dialogs;
using PrismQuantDesktop.Services;

internal static partial class TerminalCheck
{
    private static void CheckEmergency(Window owner, PrismApiClient api, Offline offline)
    {
        int sent = 0;
        string status = "{}";
        object receipt = new { ok = false };
        var statusCode = System.Net.HttpStatusCode.OK;
        offline.ChannelResponse = uri => Task.FromResult(uri.AbsolutePath == "/api/security/status" ? status : "{}");
        offline.ActionResponse = (path, _) =>
        {
            if (path is "/api/kill" or "/api/resume") sent++;
            return new(statusCode) { Content = new StringContent(JsonSerializer.Serialize(receipt)) };
        };
        KillResumeDialog Open(bool kill)
        {
            var dialog = new KillResumeDialog(api, kill);
            _ = dialog.ShowDialog<bool>(owner);
            Pump(140);
            return dialog;
        }
        void Confirm(KillResumeDialog d) => Finish((Task)Call(d, "ExecuteAsync")!);
        try
        {
            var stop = Open(true);
            Check(!stop.GetVisualDescendants().OfType<TextBlock>().Any(b => b.Text?.Contains("撤消美股") == true),
                "急停未核对券商却承诺撤消全部挂单");
            Confirm(stop);
            Check(!stop.Succeeded && stop.IsVisible, "急停仅收到通用响应即显示生效");
            receipt = new { ok = false, kill_switch = true, code = "DOWNGRADE_TO_PAPER_FAILED",
                execution_mode = "live", vault = new { @sealed = true } };
            statusCode = System.Net.HttpStatusCode.InternalServerError;
            if (stop.IsVisible) Confirm(stop);
            Check(stop.Succeeded && stop.ResultMessage.Contains("急停已生效") && stop.ResultMessage.Contains("降级未确认")
                && stop.ResultMessage.Contains("核对各渠道挂单"), "急停生效但降级失败未分别告知");
            if (stop.IsVisible) stop.Close();

            statusCode = System.Net.HttpStatusCode.OK;
            receipt = new { ok = true, kill_switch = true, execution_mode = "paper", vault = new { @sealed = true } };
            var holdDialog = Open(true);
            var button = Get<SkiaSlideToConfirmControl>(holdDialog, "_slideConfirm");
            void Move(Key key) => button.RaiseEvent(new KeyEventArgs { Key = key, RoutedEvent = InputElement.KeyDownEvent });
            sent = 0;
            Move(Key.Space);
            Move(Key.Enter);
            Move(Key.Right);
            Move(Key.Right);
            Move(Key.Left);
            Move(Key.Enter);
            Check(sent == 0, "未滑到终点就提交急停");
            for (int i = 0; i < 3; i++) Move(Key.Right);
            Move(Key.Enter);
            Move(Key.Enter);
            for (int i = 0; i < 75 && !holdDialog.Succeeded; i++) Pump(25);
            Check(sent == 1 && holdDialog.Succeeded && holdDialog.ResultMessage.Contains("已切回模拟"), "滑动没有恰好提交一次急停");
            if (holdDialog.IsVisible) holdDialog.Close();

            var missing = Open(false);
            sent = 0;
            Confirm(missing);
            Check(sent == 0 && !missing.Succeeded, "缺少金库状态时仍提交解除急停");
            if (missing.IsVisible) missing.Close();

            status = JsonSerializer.Serialize(new { ok = true, vault = new { enrolled = true } });
            var armed = Open(false);
            var auth = Get<ComboBox>(armed, "_authMethodCombo");
            auth.SelectedIndex = 1;
            Pump();
            Check(Get<TextBox>(armed, "_factorBox").PasswordChar != '\0' && Get<TextBox>(armed, "_totpBox").PasswordChar != '\0',
                "恢复验证输入会直接显示在屏幕上");
            sent = 0;
            Confirm(armed);
            Check(sent == 0 && armed.IsVisible, "未输入验证信息仍发出恢复请求");
            if (armed.IsVisible) armed.Close();

            status = JsonSerializer.Serialize(new { ok = true, vault = new { enrolled = false } });
            var mismatched = Open(false);
            receipt = new { ok = true, kill_switch = true };
            Confirm(mismatched);
            Check(!mismatched.Succeeded && mismatched.IsVisible, "回执仍然急停却通知解除成功");
            receipt = new { ok = true, kill_switch = false };
            var slide = Get<SkiaSlideToConfirmControl>(mismatched, "_slideConfirm");
            void Press(Key key) => slide.RaiseEvent(new KeyEventArgs { Key = key, RoutedEvent = InputElement.KeyDownEvent });
            sent = 0;
            Press(Key.Enter);
            Check(sent == 0, "仅回车跳过了解除急停确认");
            for (int i = 0; i < 4; i++) Press(Key.Right);
            Press(Key.Enter);
            Pump(180);
            Check(mismatched.Succeeded && sent == 1 && !mismatched.ResultMessage.Contains("引擎已恢复"), "恢复回执被误解成已启动引擎");
            if (mismatched.IsVisible) mismatched.Close();
        }
        finally { offline.ChannelResponse = null; offline.ActionResponse = null; }
    }
}

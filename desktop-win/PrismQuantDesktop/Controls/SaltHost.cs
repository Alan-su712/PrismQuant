using System.Buffers.Binary;
using System.Diagnostics;
using System.Text;

namespace PrismQuantDesktop.Controls;

// 桌面进程拥有渲染子进程。只传静态导航项与布局，不传窗口画面、设置值或业务模型。
internal static class SaltHost
{
    private static readonly SemaphoreSlim Gate = new(1);
    private static readonly string Root = Path.Combine(AppContext.BaseDirectory, "SaltUI");
    private static readonly string Java = Path.Combine(Root, "jre", "bin", "java.exe");
    private const int IdleMs = 30000;
    private static readonly System.Threading.Timer Idle = new(_ => ReleaseIdle());
    private static long _lastFrame;
    private static Process? _process;
    internal static bool Available { get; private set; } = File.Exists(Java);

    private static Process Launch()
    {
        var config = new ProcessStartInfo(Java)
        {
            WorkingDirectory = AppContext.BaseDirectory, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true,
        };
        config.Environment.Clear();
        foreach (var key in new[] { "SystemRoot", "TEMP", "TMP", "LOCALAPPDATA", "USERPROFILE" })
            config.Environment[key] = Environment.GetEnvironmentVariable(key);
        foreach (var arg in new[] { "-Djava.awt.headless=true", "--enable-native-access=ALL-UNNAMED",
            "-Xms8m", "-Xmx64m", "-XX:+UseSerialGC", "-XX:ActiveProcessorCount=2",
            "-XX:TieredStopAtLevel=1", "-XX:MinHeapFreeRatio=10", "-XX:MaxHeapFreeRatio=20",
            "-cp", Path.Combine(Root, "lib", "*"), "MainKt" })
            config.ArgumentList.Add(arg);
        var process = Process.Start(config)!;
        process.BeginErrorReadLine();
        return process;
    }

    // 位图留在桌面端。只在管道空闲时回收本进程创建的绘制器。
    private static void ReleaseIdle()
    {
        if (!Gate.Wait(0)) return;
        try
        {
            if (_process == null) return;
            long remaining = IdleMs - (Environment.TickCount64 - _lastFrame);
            if (remaining > 0) Idle.Change(remaining, Timeout.Infinite);
            else CloseRenderer();
        }
        finally { Gate.Release(); }
    }

    private static void CloseRenderer()
    {
        using var process = _process;
        _process = null;
        if (process == null) return;
        try
        {
            process.StandardInput.Close();
            if (!process.WaitForExit(500)) process.Kill();
        }
        catch (Exception ex) { Trace.TraceWarning("导航进程回收异常。" + ex.GetType().Name); }
    }

    internal static async Task<byte[]?> Request(string request, CancellationToken cancellation)
    {
        await Gate.WaitAsync(cancellation).ConfigureAwait(false);
        try
        {
            if (!Available) return null;
            using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(_process == null ? 12 : 3));
            var token = timeout.Token;
            _process ??= Launch();
            var writer = _process.StandardInput.BaseStream;
            var reader = _process.StandardOutput.BaseStream;
            await writer.WriteAsync(Encoding.UTF8.GetBytes(request + "\n"), token).ConfigureAwait(false);
            await writer.FlushAsync(token).ConfigureAwait(false);
            var header = new byte[4];
            await reader.ReadExactlyAsync(header, token).ConfigureAwait(false);
            int value = BinaryPrimitives.ReadInt32BigEndian(header);
            if (value is <= 0 or > 32_000_000) throw new InvalidDataException();
            var pixels = new byte[value];
            await reader.ReadExactlyAsync(pixels, token).ConfigureAwait(false);
            _lastFrame = Environment.TickCount64;
            Idle.Change(IdleMs, Timeout.Infinite);
            return pixels;
        }
        catch (Exception ex)
        {
            Trace.TraceWarning("导航组件未响应，已切回本机控件。" + ex.GetType().Name);
            Available = false;
            CloseRenderer();
            return null;
        }
        finally { Gate.Release(); }
    }
}

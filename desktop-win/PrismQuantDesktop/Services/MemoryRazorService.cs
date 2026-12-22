using System.Diagnostics;
using System.IO;
using System.Runtime;
using System.Runtime.InteropServices;

namespace PrismQuantDesktop.Services;

/// <summary>
/// PrismQuant 「剃刀计划 (Project Razor)」冷启动探针与后台内存瘦身引擎：
/// - 毫秒级记录冷启动全链路耗时（ProcessStart -> FrameworkInit -> FirstFrame -> HomeHydrated）写入 startup_perf.log
/// - 最小化至系统托盘后执行无感低开销 GC 压缩 + Win32 EmptyWorkingSet 物理内存页回收，待机内存大幅下降
/// </summary>
public static class MemoryRazorService
{
    private static readonly Stopwatch BootSw = Stopwatch.StartNew();
    private static readonly List<string> Milestones = [];
    private static readonly object LogLock = new();
    private static CancellationTokenSource? _trimCts;
    private static CancellationTokenSource? _idleGcCts;

    [DllImport("psapi.dll", SetLastError = true)]
    private static extern bool EmptyWorkingSet(IntPtr hProcess);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetProcessWorkingSetSize(IntPtr hProcess, nint dwMinimumWorkingSetSize, nint dwMaximumWorkingSetSize);

    public static long ElapsedBootMs => BootSw.ElapsedMilliseconds;

    public static void MarkMilestone(string stage, bool flushToDisk = false)
    {
        long ms = BootSw.ElapsedMilliseconds;
        double ramMb = 0;
        try
        {
            using var proc = Process.GetCurrentProcess();
            ramMb = proc.WorkingSet64 / (1024.0 * 1024.0);
        }
        catch { }

        string entry = $"{stage}={ms}ms (WS={ramMb:F1}MB)";
        lock (LogLock)
        {
            Milestones.Add(entry);
            if (!flushToDisk) return;
            string line = $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] RAZOR_BOOT | {string.Join(" -> ", Milestones)}";
            Milestones.Clear();
            _ = Task.Run(() =>
            {
                try
                {
                    DesktopPaths.AppendRotatingLog("startup_perf.log", line);
                }
                catch { }
            });
        }
    }

    /// <summary>最小化到系统托盘后延迟 2.5 秒温和释放未用物理页与 LOH 碎片（不影响瞬间唤醒速度）。</summary>
    public static void ScheduleTrayMemoryTrim()
    {
        CancelPendingTrim();
        var cts = new CancellationTokenSource();
        _trimCts = cts;
        _ = Task.Run(async () =>
        {
            try
            {
                await Task.Delay(2500, cts.Token);
                if (cts.IsCancellationRequested) return;
                TrimWorkingSetNow("tray_idle");
            }
            catch (OperationCanceledException) { }
            catch { }
        }, cts.Token);
    }

    public static void CancelPendingTrim()
    {
        try { _trimCts?.Cancel(); _trimCts?.Dispose(); } catch { }
        _trimCts = null;
    }

    /// <summary>非活跃重型视图 LRU 淘汰后防抖触发一次非阻塞 GC，避免切页连点时反复回收。</summary>
    public static void ScheduleIdleGc(string reason = "view_evict")
    {
        try { _idleGcCts?.Cancel(); _idleGcCts?.Dispose(); } catch { }
        var cts = new CancellationTokenSource();
        _idleGcCts = cts;
        _ = Task.Run(async () =>
        {
            try
            {
                await Task.Delay(1500, cts.Token).ConfigureAwait(false);
                if (cts.IsCancellationRequested) return;
                GCSettings.LargeObjectHeapCompactionMode = GCLargeObjectHeapCompactionMode.CompactOnce;
                GC.Collect(2, GCCollectionMode.Optimized, blocking: false, compacting: true);
            }
            catch (OperationCanceledException) { }
            catch { }
        }, cts.Token);
    }

    public static void TrimWorkingSetNow(string reason = "manual")
    {
        try
        {
            double beforeMb = 0;
            using (var p0 = Process.GetCurrentProcess()) beforeMb = p0.WorkingSet64 / (1024.0 * 1024.0);

            GCSettings.LargeObjectHeapCompactionMode = GCLargeObjectHeapCompactionMode.CompactOnce;
            GC.Collect(2, GCCollectionMode.Optimized, blocking: false, compacting: true);
            GC.WaitForPendingFinalizers();

            using var proc = Process.GetCurrentProcess();
            if (!EmptyWorkingSet(proc.Handle))
                SetProcessWorkingSetSize(proc.Handle, -1, -1);

            proc.Refresh();
            double afterMb = proc.WorkingSet64 / (1024.0 * 1024.0);
            DesktopPaths.AppendRotatingLog("startup_perf.log",
                $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss}] RAZOR_TRIM ({reason}) | WS {beforeMb:F1}MB -> {afterMb:F1}MB");
        }
        catch { }
    }
}

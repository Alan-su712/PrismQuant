using System.IO;
using System.Media;

namespace PrismQuantDesktop.Services;

/// <summary>
/// Lumen OS 桌面端专属交易大厅声效雷达（零外部 WAV 依赖 · 纯内存 PCM 谐波合成）：
/// - TradeFill：清脆双音上行成交提示音
/// - PriceAlert：极简低噪价格预警雷达滴音
/// - RiskSiren：风控熔断 / 对账漂移双脉冲警示音
/// 自动遵循通知中心「免打扰 (DND)」设置，支持常规设置页独立开关持久化。
/// </summary>
public static class AudioRadarService
{
    private const string ConfigFileName = "desktop_audio.json";
    private sealed class AudioConfigDto { public bool Enabled { get; set; } = true; }

    private static readonly object Gate = new();
    private static bool? _enabled;
    private static byte[]? _wavFill;
    private static byte[]? _wavAlert;
    private static byte[]? _wavSiren;

    public static bool Enabled
    {
        get
        {
            lock (Gate)
            {
                _enabled ??= DesktopPaths.ReadJson<AudioConfigDto>(ConfigFileName)?.Enabled ?? true;
                return _enabled.Value;
            }
        }
        set
        {
            lock (Gate)
            {
                _enabled = value;
                DesktopPaths.WriteJsonAtomic(ConfigFileName, new AudioConfigDto { Enabled = value }, indented: false);
            }
        }
    }

    public static void PlayTradeFill()
    {
        if (!CanPlay()) return;
        _wavFill ??= SynthesizeChime([(880.0, 0.065), (1318.5, 0.095)], gain: 0.18);
        PlayBytesAsync(_wavFill);
    }

    public static void PlayPriceAlert()
    {
        if (!CanPlay()) return;
        _wavAlert ??= SynthesizeChime([(1046.5, 0.07), (0.0, 0.04), (1046.5, 0.09)], gain: 0.20);
        PlayBytesAsync(_wavAlert);
    }

    public static void PlayRiskSiren()
    {
        // 紧急熔断与对账漂移即使免打扰未关也播放（仅受总音频开关控制）
        if (!Enabled) return;
        _wavSiren ??= SynthesizeChime([(523.25, 0.11), (392.0, 0.14), (523.25, 0.11)], gain: 0.26);
        PlayBytesAsync(_wavSiren);
    }

    private static bool CanPlay() => Enabled && !NotificationCenterService.DoNotDisturb;

    private static void PlayBytesAsync(byte[] wavData)
    {
        _ = Task.Run(() =>
        {
            try
            {
                using var ms = new MemoryStream(wavData, writable: false);
                using var player = new SoundPlayer(ms);
                player.PlaySync();
            }
            catch { }
        });
    }

    private static byte[] SynthesizeChime((double FreqHz, double DurationSec)[] tones, double gain)
    {
        const int sampleRate = 22050;
        var samples = new List<short>();
        foreach (var (freq, dur) in tones)
        {
            int count = Math.Max(1, (int)(sampleRate * dur));
            for (int i = 0; i < count; i++)
            {
                if (freq <= 1.0) { samples.Add(0); continue; }
                double t = (double)i / sampleRate;
                double env = Math.Min(1.0, i / (sampleRate * 0.008)) * Math.Exp(-t * 14.0);
                double wave = Math.Sin(2.0 * Math.PI * freq * t) + 0.25 * Math.Sin(4.0 * Math.PI * freq * t);
                double val = Math.Clamp(wave * env * gain, -0.95, 0.95);
                samples.Add((short)(val * short.MaxValue));
            }
        }

        int dataBytes = samples.Count * 2;
        using var ms = new MemoryStream(44 + dataBytes);
        using var bw = new BinaryWriter(ms);
        bw.Write("RIFF"u8.ToArray());
        bw.Write(36 + dataBytes);
        bw.Write("WAVE"u8.ToArray());
        bw.Write("fmt "u8.ToArray());
        bw.Write(16);
        bw.Write((short)1); // PCM
        bw.Write((short)1); // Mono
        bw.Write(sampleRate);
        bw.Write(sampleRate * 2);
        bw.Write((short)2);
        bw.Write((short)16);
        bw.Write("data"u8.ToArray());
        bw.Write(dataBytes);
        foreach (short s in samples) bw.Write(s);
        return ms.ToArray();
    }
}

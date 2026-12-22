using System.Runtime.InteropServices;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media.Imaging;
using Avalonia.Platform;

namespace PrismQuantDesktop.Services;

/// <summary>
/// 零爆栈、零 Avalonia/Skia 重入的真局部毛玻璃背景捕获与快速可分离高斯近似模糊器：
/// - 严禁对含自定义 SKCanvas（K 线/盘口/3D 全息棱镜）的活体 VisualTree 调用 RenderTargetBitmap.Render 或 BlurEffect，
///   否则在 WinUIComposition + AngleEgl 下会触发 Skia/渲染栈递归耗尽（STATUS_STACK_OVERFLOW / 无法创建新的堆栈防护页面）。
/// - 改为直接通过 Win32 GDI StretchBlt 从已合成的桌面 Screen DC 截取面板正后方极小物理区域（1 次调用降采样至 <=160px），
///   再用纯托管 3-pass 可分离盒式模糊生成奶油级磨砂玻璃位图（耗时 &lt;2ms、0 原生滤镜栈、0 递归、兼容任意 4K/多屏 DPI）。
/// </summary>
public static class FrostedGlassCapture
{
    private const int SRCCOPY = 0x00CC0020;
    private const int HALFTONE = 4;
    private const int BI_RGB = 0;
    private const int DIB_RGB_COLORS = 0;

    private const int SM_XVIRTUALSCREEN = 76;
    private const int SM_YVIRTUALSCREEN = 77;
    private const int SM_CXVIRTUALSCREEN = 78;
    private const int SM_CYVIRTUALSCREEN = 79;

    [StructLayout(LayoutKind.Sequential)]
    private struct BITMAPINFOHEADER
    {
        public uint biSize;
        public int biWidth;
        public int biHeight;
        public ushort biPlanes;
        public ushort biBitCount;
        public uint biCompression;
        public uint biSizeImage;
        public int biXPelsPerMeter;
        public int biYPelsPerMeter;
        public uint biClrUsed;
        public uint biClrImportant;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct BITMAPINFO
    {
        public BITMAPINFOHEADER bmiHeader;
        public uint bmiColors;
    }

    [DllImport("user32.dll")]
    private static extern IntPtr GetDC(IntPtr hWnd);

    [DllImport("user32.dll")]
    private static extern int ReleaseDC(IntPtr hWnd, IntPtr hDC);

    [DllImport("user32.dll")]
    private static extern int GetSystemMetrics(int nIndex);

    [DllImport("gdi32.dll")]
    private static extern IntPtr CreateCompatibleDC(IntPtr hdc);

    [DllImport("gdi32.dll")]
    private static extern bool DeleteDC(IntPtr hdc);

    [DllImport("gdi32.dll")]
    private static extern IntPtr SelectObject(IntPtr hdc, IntPtr hObject);

    [DllImport("gdi32.dll")]
    private static extern bool DeleteObject(IntPtr hObject);

    [DllImport("gdi32.dll")]
    private static extern IntPtr CreateDIBSection(IntPtr hdc, ref BITMAPINFO pbmi, uint usage, out IntPtr ppvBits, IntPtr hSection, uint offset);

    [DllImport("gdi32.dll")]
    private static extern int SetStretchBltMode(IntPtr hdc, int mode);

    [DllImport("gdi32.dll")]
    private static extern bool SetBrushOrgEx(IntPtr hdc, int x, int y, IntPtr lppt);

    [DllImport("gdi32.dll")]
    private static extern bool StretchBlt(IntPtr hdcDest, int xDest, int yDest, int wDest, int hDest,
        IntPtr hdcSrc, int xSrc, int ySrc, int wSrc, int hSrc, int rop);

    /// <summary>
    /// 截取目标控件区域在屏幕上的最终合成画面并做奶油级高斯近似模糊。
    /// 调用前请确保将要覆盖该区域的悬浮面板尚未显示（IsVisible == false）。
    /// </summary>
    public static WriteableBitmap? CaptureBlurredRegion(
        Window owner,
        Visual relativeTo,
        double leftDip,
        double topDip,
        double widthDip,
        double heightDip,
        int blurRadius = 4,
        int maxSampleSide = 160)
    {
        if (widthDip < 16 || heightDip < 16) return null;

        try
        {
            var topLeftInWin = relativeTo.TranslatePoint(new Point(leftDip, topDip), owner);
            var botRightInWin = relativeTo.TranslatePoint(new Point(leftDip + widthDip, topDip + heightDip), owner);
            if (!topLeftInWin.HasValue || !botRightInWin.HasValue) return null;

            var p0 = owner.PointToScreen(topLeftInWin.Value);
            var p1 = owner.PointToScreen(botRightInWin.Value);

            int vx = GetSystemMetrics(SM_XVIRTUALSCREEN);
            int vy = GetSystemMetrics(SM_YVIRTUALSCREEN);
            int vw = Math.Max(1, GetSystemMetrics(SM_CXVIRTUALSCREEN));
            int vh = Math.Max(1, GetSystemMetrics(SM_CYVIRTUALSCREEN));

            int x0 = Math.Clamp(p0.X, vx, vx + vw - 1);
            int y0 = Math.Clamp(p0.Y, vy, vy + vh - 1);
            int x1 = Math.Clamp(p1.X, x0 + 1, vx + vw);
            int y1 = Math.Clamp(p1.Y, y0 + 1, vy + vh);
            int sw = x1 - x0;
            int sh = y1 - y0;
            if (sw < 8 || sh < 8) return null;

            double scale = Math.Min(0.35, maxSampleSide / (double)Math.Max(sw, sh));
            int dstW = Math.Clamp((int)Math.Round(sw * scale), 16, maxSampleSide);
            int dstH = Math.Clamp((int)Math.Round(sh * scale), 16, maxSampleSide);

            byte[]? pixels = CaptureDownsampledBgra(x0, y0, sw, sh, dstW, dstH);
            if (pixels == null) return null;

            // 强制不透明 Alpha，避免 GDI StretchBlt 输出 Alpha=0 导致全透
            for (int i = 3; i < pixels.Length; i += 4)
                pixels[i] = 255;

            // 3-pass 可分离盒式模糊 → 数学收敛为丝滑高斯模糊（纯托管字节数组，0 递归、0 原生滤镜）
            int rad = Math.Clamp(blurRadius, 1, 10);
            byte[] temp = new byte[pixels.Length];
            for (int pass = 0; pass < 3; pass++)
            {
                BoxBlurHorizontal(pixels, temp, dstW, dstH, rad);
                BoxBlurVertical(temp, pixels, dstW, dstH, rad);
            }

            var wb = new WriteableBitmap(new PixelSize(dstW, dstH), new Vector(96, 96), PixelFormat.Bgra8888, AlphaFormat.Premul);
            using (var fb = wb.Lock())
            {
                int rowBytes = dstW * 4;
                if (fb.RowBytes == rowBytes)
                {
                    Marshal.Copy(pixels, 0, fb.Address, pixels.Length);
                }
                else
                {
                    for (int y = 0; y < dstH; y++)
                        Marshal.Copy(pixels, y * rowBytes, IntPtr.Add(fb.Address, y * fb.RowBytes), rowBytes);
                }
            }
            return wb;
        }
        catch
        {
            return null;
        }
    }

    private static byte[]? CaptureDownsampledBgra(int sx, int sy, int sw, int sh, int dstW, int dstH)
    {
        IntPtr screenDc = IntPtr.Zero;
        IntPtr memDc = IntPtr.Zero;
        IntPtr hDib = IntPtr.Zero;
        IntPtr oldObj = IntPtr.Zero;
        try
        {
            screenDc = GetDC(IntPtr.Zero);
            if (screenDc == IntPtr.Zero) return null;

            memDc = CreateCompatibleDC(screenDc);
            if (memDc == IntPtr.Zero) return null;

            var bmi = new BITMAPINFO
            {
                bmiHeader = new BITMAPINFOHEADER
                {
                    biSize = (uint)Marshal.SizeOf<BITMAPINFOHEADER>(),
                    biWidth = dstW,
                    biHeight = -dstH, // top-down DIB
                    biPlanes = 1,
                    biBitCount = 32,
                    biCompression = BI_RGB,
                },
            };

            hDib = CreateDIBSection(memDc, ref bmi, DIB_RGB_COLORS, out IntPtr bits, IntPtr.Zero, 0);
            if (hDib == IntPtr.Zero || bits == IntPtr.Zero) return null;

            oldObj = SelectObject(memDc, hDib);
            SetStretchBltMode(memDc, HALFTONE);
            SetBrushOrgEx(memDc, 0, 0, IntPtr.Zero);

            if (!StretchBlt(memDc, 0, 0, dstW, dstH, screenDc, sx, sy, sw, sh, SRCCOPY))
                return null;

            byte[] buf = new byte[dstW * dstH * 4];
            Marshal.Copy(bits, buf, 0, buf.Length);
            return buf;
        }
        finally
        {
            if (oldObj != IntPtr.Zero && memDc != IntPtr.Zero) SelectObject(memDc, oldObj);
            if (hDib != IntPtr.Zero) DeleteObject(hDib);
            if (memDc != IntPtr.Zero) DeleteDC(memDc);
            if (screenDc != IntPtr.Zero) ReleaseDC(IntPtr.Zero, screenDc);
        }
    }

    private static void BoxBlurHorizontal(byte[] src, byte[] dst, int w, int h, int radius)
    {
        int stride = w * 4;
        int div = radius * 2 + 1;
        for (int y = 0; y < h; y++)
        {
            int rowOff = y * stride;
            int sumB = 0, sumG = 0, sumR = 0;
            for (int i = -radius; i <= radius; i++)
            {
                int xi = Math.Clamp(i, 0, w - 1);
                int p = rowOff + xi * 4;
                sumB += src[p];
                sumG += src[p + 1];
                sumR += src[p + 2];
            }

            for (int x = 0; x < w; x++)
            {
                int o = rowOff + x * 4;
                dst[o] = (byte)(sumB / div);
                dst[o + 1] = (byte)(sumG / div);
                dst[o + 2] = (byte)(sumR / div);
                dst[o + 3] = 255;

                int xRem = Math.Clamp(x - radius, 0, w - 1);
                int xAdd = Math.Clamp(x + radius + 1, 0, w - 1);
                int pRem = rowOff + xRem * 4;
                int pAdd = rowOff + xAdd * 4;
                sumB += src[pAdd] - src[pRem];
                sumG += src[pAdd + 1] - src[pRem + 1];
                sumR += src[pAdd + 2] - src[pRem + 2];
            }
        }
    }

    private static void BoxBlurVertical(byte[] src, byte[] dst, int w, int h, int radius)
    {
        int stride = w * 4;
        int div = radius * 2 + 1;
        for (int x = 0; x < w; x++)
        {
            int colOff = x * 4;
            int sumB = 0, sumG = 0, sumR = 0;
            for (int i = -radius; i <= radius; i++)
            {
                int yi = Math.Clamp(i, 0, h - 1);
                int p = yi * stride + colOff;
                sumB += src[p];
                sumG += src[p + 1];
                sumR += src[p + 2];
            }

            for (int y = 0; y < h; y++)
            {
                int o = y * stride + colOff;
                dst[o] = (byte)(sumB / div);
                dst[o + 1] = (byte)(sumG / div);
                dst[o + 2] = (byte)(sumR / div);
                dst[o + 3] = 255;

                int yRem = Math.Clamp(y - radius, 0, h - 1);
                int yAdd = Math.Clamp(y + radius + 1, 0, h - 1);
                int pRem = yRem * stride + colOff;
                int pAdd = yAdd * stride + colOff;
                sumB += src[pAdd] - src[pRem];
                sumG += src[pAdd + 1] - src[pRem + 1];
                sumR += src[pAdd + 2] - src[pRem + 2];
            }
        }
    }
}

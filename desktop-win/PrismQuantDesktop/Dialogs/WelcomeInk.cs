using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using PrismQuantDesktop.Services;
using SkiaSharp;

namespace PrismQuantDesktop.Dialogs;

internal sealed class WelcomeInk : Control
{
    private readonly (string Welcome, string Hello) _words = LocaleService.CurrentLanguage switch
    {
        "zh-TW" => ("歡迎使用", "哈囉"),
        "en-US" => ("welcome", "hello"),
        "ja-JP" => ("ようこそ", "こんにちは"),
        "ko-KR" => ("환영합니다", "안녕하세요"),
        "de-DE" => ("willkommen", "hallo"),
        "fr-FR" => ("bienvenue", "bonjour"),
        "es-ES" => ("bienvenido", "hola"),
        _ => ("欢迎使用", "你好")
    };
    private readonly List<(Point P, double Length, bool Lift)> _points = [];
    private double _progress, _width, _weight;
    private int _generation;

    private readonly LinearGradientBrush _glass;
    private readonly IBrush _rim;
    private readonly IBrush _shade;

    public WelcomeInk(bool dark)
    {
        Height = UiScale.BrandIcon + UiScale.Group;
        var white = Color.Parse(WorkstationTheme.Card.Day);
        var blue = Color.Parse(dark ? WorkstationTheme.Accent.Night : WorkstationTheme.Accent.Day);
        var ink = Color.Parse(dark ? WorkstationTheme.Text.Night : WorkstationTheme.Text.Day);
        _rim = new SolidColorBrush(white, dark ? .82 : .94);
        _shade = new SolidColorBrush(Color.Parse(WorkstationTheme.Text.Day), dark ? .36 : .2);
        _glass = new LinearGradientBrush
        {
            StartPoint = new RelativePoint(0, .8, RelativeUnit.Relative),
            EndPoint = new RelativePoint(1, .25, RelativeUnit.Relative),
            Opacity = dark ? .82 : .95,
            GradientStops = { new(blue, 0), new(blue, .24), new(ink, .82), new(blue, 1) },
        };
        Avalonia.Automation.AutomationProperties.SetName(this, _words.Welcome + " · " + _words.Hello);
        AttachedToVisualTree += async (_, _) =>
        {
            int version = ++_generation;
            for (bool first = true; version == _generation; first = !first)
            {
                Trace(first ? _words.Welcome : _words.Hello);
                await MotionEngine.Transition(this, first ? 2350 : 1800, eased =>
                {
                    double t = 1 - Math.Cbrt(1 - eased);
                    _progress = t - .08 * Math.Sin(2 * Math.PI * t);
                    InvalidateVisual();
                }, delay: 160, fromFirstFrame: true);
                if (!MotionEngine.Enabled || version != _generation) return;
                await Task.Delay(1350);
                if (!MotionEngine.Enabled || version != _generation) return;
                await MotionEngine.Transition(this, 360, p => Opacity = 1 - p);
                if (version != _generation) return;
                _progress = 0;
                Opacity = 1;
            }
        };
        DetachedFromVisualTree += (_, _) => ++_generation;
    }

    // 每个移笔点独立起笔。按累计弧长推进，保留折返和交叉处的书写顺序。
    private void Trace(string text)
    {
        _weight = text switch { "你好" => 9.8, "哈囉" => 6.6, "こんにちは" => 13, "안녕하세요" => 10, "bonjour" or "hallo" or "hola" => 9, "ようこそ" => 7, _ => 6 };
        _points.Clear();
        _width = 0;
        double length = 0;
        void Append(string data, double advance)
        {
            using var path = SKPath.ParseSvgPathData(data);
            using var measure = new SKPathMeasure(path, false, 4);
            do
            {
                int count = Math.Max(1, (int)Math.Ceiling(measure.Length / .85));
                for (int i = 0; i <= count; i++)
                {
                    var p = measure.GetPosition(measure.Length * i / count);
                    if (i != 0) length += measure.Length / count;
                    _points.Add((new Point(_width + p.X, p.Y), length, i == 0));
                }
            } while (measure.NextContour());
            _width += advance;
        }

        // 连写的英文整词共用同一条笔迹，交叉处按书写顺序通过。
        if (text == "hello")
            Append("M2 77C49 53 60 7 41 10C27 12 26 47 20 86C24 55 38 43 49 49C64 57 38 91 69 86C109 80 110 43 91 47C73 50 72 89 99 87C141 84 170 6 146 10C130 12 118 86 145 86C181 86 212 5 187 10C172 13 160 87 187 87C199 87 206 76 210 65C218 37 249 42 244 68C239 95 204 92 210 65C213 52 224 41 237 49Q258 64 265 48", 267);
        else if (text == "welcome")
            Append("M5 45C-9 101 13 98 32 46C23 106 53 92 63 45C55 81 89 68 96 56C104 39 81 38 74 60C60 111 133 79 138 21C139 3 124 7 118 28C104 79 116 105 151 59C171 31 184 49 174 54C167 38 139 63 149 81C156 94 184 81 192 59C203 32 234 45 224 70C214 98 182 91 192 59C196 47 210 38 222 49C234 60 243 57 251 46L245 85C255 46 280 27 274 59L270 85C283 41 308 30 299 63C292 91 304 90 322 69C346 67 361 41 342 44C317 48 312 116 377 60", 378);
        // 按参考图的落笔方向绘制整词，交叉处保持连续。
        else if (text == "hallo")
            Append("M2 63C24 57 60 4 43 5C28 5 23 44 17 77C25 43 55 31 48 56C39 88 58 80 73 58" +
                   "C85 39 111 41 108 51C84 29 55 77 78 79C92 80 105 56 110 45C98 93 123 78 145 53" +
                   "C182 10 159 1 146 26C136 44 125 78 151 80C170 81 201 34 201 19C201 0 182 18 176 46" +
                   "C166 92 195 87 212 62C226 39 252 44 248 64C244 87 206 88 213 62C217 46 230 44 241 49Q263 63 274 43", 278);
        else if (text == "hola")
            Append("M2 62C24 56 66 4 42 5C26 6 22 42 17 78C26 42 53 39 48 58C41 90 70 77 77 57" +
                   "C88 34 118 41 111 65C104 88 68 83 77 57C85 37 100 46 106 52C135 77 171 5 151 5" +
                   "C135 5 118 77 145 80C164 83 173 57 187 49Q204 39 214 51C198 30 158 71 179 80" +
                   "C191 85 207 62 215 46C207 74 222 94 239 72", 244);
        else if (text == "bonjour")
            Append("M1 66C35 57 70 5 45 6C27 7 9 77 36 76C56 75 63 39 42 47C35 54 50 65 73 54" +
                   "C97 28 116 55 96 72C77 88 57 63 78 49C95 37 104 69 124 47L116 75" +
                   "C132 37 157 41 148 62C141 86 170 74 182 47C177 72 170 99 155 95C136 85 198 82 209 56" +
                   "C219 36 251 44 240 66C231 86 201 81 209 56C224 29 244 72 265 47" +
                   "C254 83 278 88 295 48C283 100 319 66 326 46Q352 48 344 60C335 79 353 85 368 67M185 29L186 29", 373);
        // 假名按整句运笔，保留短点和折锋，长弧以相邻字的起笔为落点。
        else if (text == "ようこそ")
            Append("M46 36Q60 35 76 29" +
                   "M44 11C40 32 54 85 25 85C2 86 3 59 33 64Q55 66 77 81" +
                   "M96 44C155 19 163 63 116 90" +
                   "Q145 81 167 60C153 85 189 89 219 80M103 12Q116 18 134 18" +
                   "M171 28C182 22 206 21 217 25L202 35" +
                   "M251 18C267 19 292 9 297 14C302 20 268 41 243 55Q277 43 325 38" +
                   "C282 40 249 84 300 88Q314 89 327 82", 340);
        else if (text == "こんにちは")
            Append("M14 16C55 17 83 32 47 42M22 52C-14 79 33 94 73 81C90 77 119 23 130 10Q105 45 93 87C116 49 136 58 140 78C145 95 169 87 179 65" +
                   "M214 12Q199 43 200 91M228 27C265 28 291 41 266 50M234 63C209 88 248 93 279 84" +
                   "M302 27C327 43 385 46 368 22C347 9 319 37 308 66C348 41 394 66 363 88Q346 99 310 91" +
                   "M416 12Q403 49 400 91M438 28Q462 31 492 26M462 10C464 43 474 97 443 93C416 90 425 67 448 71Q468 74 493 92", 500);
        // 韩文保留音节内部结构，收音向右上带出，接到下一音节。
        else if (text == "환영합니다")
            Append("M26 9Q34 13 42 11M11 24Q31 19 56 18" +
                   "M36 27C11 27 10 48 31 45C49 43 55 23 34 28M31 46L28 57" +
                   "M6 61Q31 57 54 51C65 47 66 23 70 10L61 68M65 37L82 32" +
                   "M21 71Q16 88 24 89C51 89 91 74 97 46C99 36 92 32 103 22" +
                   "C124 4 146 28 126 44C111 56 86 45 105 21" +
                   "M137 24L158 19M136 41L156 35M162 9L155 53" +
                   "M139 59C119 56 97 78 116 87C133 95 163 78 151 64Q145 57 132 60" +
                   "M198 10Q205 12 214 11M181 24Q201 19 228 18" +
                   "M206 28C182 27 179 55 202 49C218 45 226 26 204 28" +
                   "C229 24 236 19 241 10L234 55M238 35L255 31" +
                   "M190 61Q188 77 189 89Q210 87 230 85M191 74Q212 70 232 70" +
                   "M234 59L230 85C254 79 268 52 273 23C270 40 261 73 271 73" +
                   "C292 73 317 61 323 37Q331 5 329 12Q320 56 319 91C328 70 350 57 354 26" +
                   "M390 21Q368 26 354 26C353 45 342 78 355 76C376 75 398 63 404 39" +
                   "Q414 -5 410 18L400 90M405 47Q420 42 430 45", 440);
        else if (text == "안녕하세요")
            Append("M26 17C4 15 0 48 21 48C43 48 47 19 26 17M66 9Q59 31 56 58Q58 32 81 32" +
                   "M24 60Q16 91 52 86C86 84 84 18 108 15Q98 48 111 47L137 44M136 21L161 21M135 33L159 33M163 9L156 57" +
                   "M143 62C121 57 115 86 138 89C164 91 164 65 143 62M211 10L234 11M196 26Q218 24 240 26" +
                   "M217 37C196 34 190 65 212 66C234 68 240 39 217 37M262 10L250 90M256 46Q266 40 278 41" +
                   "M307 25Q304 49 283 71M301 45Q310 57 315 68M316 42L332 41M337 15L328 82M356 10L347 90" +
                   "M408 12C376 9 372 48 403 48C435 48 438 12 408 12M393 59L391 80M418 59L416 79" +
                   "M370 82Q406 78 445 81", 454);
        else foreach (char c in text)
            Append(Glyph(c), c switch { '囉' => 88, 'w' or 'm' => 62, 'l' or 'i' or 'j' => 24, < 'ぁ' => 40, _ => 100 });
    }

    public override void Render(DrawingContext context)
    {
        if (_points.Count == 0 || _progress <= 0) return;
        double scale = Math.Min(Bounds.Height / 108, Bounds.Width / (_width + 36));
        double length = _progress * _points[^1].Length;
        Point Map(Point p) => new(Bounds.Width / 2 + (p.X - _width / 2) * scale, Bounds.Height / 2 + (p.Y - 50) * scale);
        var ink = new StreamGeometry();
        using (var pen = ink.Open())
        {
            for (int i = 0; i < _points.Count && _points[i].Length < length;)
            {
                pen.BeginFigure(Map(_points[i++].P), false);
                while (i < _points.Count && !_points[i].Lift)
                {
                    var next = _points[i++];
                    if (next.Length > length)
                    {
                        var prev = _points[i - 2];
                        double t = (length - prev.Length) / (next.Length - prev.Length);
                        pen.LineTo(Map(prev.P + (next.P - prev.P) * t));
                        break;
                    }
                    pen.LineTo(Map(next.P));
                }
                pen.EndFigure(false);
            }
        }
        // 用同一段笔迹叠出上沿反光与下沿暗部，收笔时各层同步停止。
        void Stroke(IBrush brush, double weight, double offset)
        {
            using var move = context.PushTransform(Matrix.CreateTranslation(offset * scale, offset * scale));
            context.DrawGeometry(null, new Pen(brush, scale * weight,
                lineCap: PenLineCap.Round, lineJoin: PenLineJoin.Round), ink);
        }
        Stroke(_shade, _weight, .85);
        Stroke(_rim, _weight * .9, -.8);
        Stroke(_glass, _weight, 0);
    }

    private static string Glyph(char c) => c switch
    {
        '欢' => "M9 29C22 26 42 21 37 35C31 55 17 74 6 80M9 44Q26 54 38 70M61 10Q55 26 42 42C61 19 105 16 81 46M65 38C64 61 56 78 35 88M64 53Q70 78 91 86",
        '迎' => "M51 12Q45 18 32 22C30 35 28 58 34 58Q38 59 48 51M58 24L56 68C56 57 53 25 62 21C84 10 89 22 83 47Q81 61 70 56M10 16Q16 20 20 27M5 45C25 34 26 41 19 54C12 66 28 68 9 80C24 60 47 95 94 79",
        '使' => "M27 13Q19 33 5 49M18 32Q18 62 17 86M36 26Q61 20 90 21M37 42Q38 49 39 57C49 57 73 53 82 54C90 33 82 32 37 42M63 10C64 51 64 79 31 88M42 65Q63 82 92 85",
        '用' => "M23 22C24 48 22 72 8 85M23 22C45 16 79 8 83 19C86 32 85 59 85 73C84 89 80 91 66 81M33 41Q51 37 73 37M30 61Q54 56 73 57M53 20Q54 51 52 83",
        '歡' => "M6 20C17 21 36 12 54 15M18 9Q19 17 23 22M44 7Q41 16 36 21" +
                 "M10 32C10 49 29 39 26 31C24 27 16 29 10 32M34 29C31 46 50 39 51 28C51 24 41 25 34 29" +
                 "M24 46Q15 60 3 66M15 57Q12 79 14 89M36 45Q39 47 40 51" +
                 "M16 57Q33 52 49 52M19 67Q34 62 44 63M17 77Q32 73 45 73M34 55Q31 66 31 82M14 86Q36 80 46 82" +
                 "M75 10C73 19 64 35 55 44C66 30 85 24 91 29Q96 33 85 46M73 41C72 61 64 79 49 90M70 58C77 72 82 80 96 84",
        '你' => "M32 17Q23 34 11 54M25 32Q26 55 25 89" +
                 "M59 13Q51 30 42 43C52 32 66 21 79 25C90 28 89 40 78 47" +
                 "M63 44C64 57 66 77 63 87C61 99 40 90 41 77C42 66 65 56 82 62C93 66 91 77 82 87",
        '好' => "M37 13C26 35 7 64 47 89" +
                 "M52 32C37 34 4 41 5 67C6 90 26 94 36 78C40 70 44 54 46 35" +
                 "M60 18C70 7 85 11 82 22Q80 30 66 38C79 48 83 82 75 89C69 95 56 83 53 70C48 50 74 51 98 57",
        '哈' => "M10 38Q9 55 10 78M10 42C14 36 25 35 26 41Q27 54 21 74M10 77Q22 76 32 76" +
                 "M66 16Q54 33 35 47M64 21Q74 35 91 46M49 51Q62 49 78 49" +
                 "M45 91C44 74 57 57 72 51M45 87C57 59 82 67 77 80Q75 89 58 96Q73 95 85 95",
        '囉' => "M1 37Q0 57 1 82M2 38Q16 36 17 42Q18 55 12 81M2 82L18 80" +
                 "M22 12L24 32M23 16C41 14 70 9 75 16Q79 21 73 31Q48 35 25 32M39 16L43 30M60 15L56 32" +
                 "M34 42L23 56L39 51M45 42C39 50 21 66 29 78Q35 84 41 77Q46 69 39 59" +
                 "M22 86L21 97M32 86L32 95M41 85L43 94" +
                 "M59 39Q55 48 47 55M53 49Q52 72 52 97M75 40L64 49M53 53Q67 50 83 51" +
                 "M54 66L82 65M54 80L83 79M68 52Q69 70 68 92M52 94Q68 92 87 92",
        'w' => "M8 44Q-10 105 29 44Q12 107 55 44Q45 76 65 59",
        'e' => "M0 62C42 49 23 27 6 53Q-13 97 41 60",
        'l' => "M0 62C53 -17 7 4 3 64Q2 89 25 60",
        'c' => "M25 50C31 30 4 43 3 68Q3 89 41 60",
        'o' => "M2 62C-7 96 32 70 28 47C22 29 -17 83 41 59",
        'm' => "M0 61L12 43L3 76Q39 11 23 76Q60 14 45 65Q40 90 63 59",
        'h' => "M0 61Q40 -18 24 15L2 76Q44 13 26 68Q23 86 41 59",
        'a' => "M28 46C4 30 -14 103 18 65L30 44Q14 99 41 59",
        'b' => "M0 62C53 -18 10 8 3 64C-2 103 53 29 20 45Q-2 75 41 60",
        'i' => "M0 62L13 44Q-7 99 25 59M17 29L18 26",
        'j' => "M0 62L17 43C-1 119 -24 101 25 59M21 28L22 25",
        'n' => "M0 61L12 43L3 75Q43 14 26 66Q21 90 41 59",
        'u' => "M0 60L10 44Q-9 107 31 44Q14 101 41 59",
        'v' => "M0 62L10 44Q-3 106 30 43Q20 72 41 59",
        'd' => "M27 46C3 29 -14 100 17 65L41 10Q5 110 41 59",
        'r' => "M0 61Q25 23 9 48L30 45Q8 97 42 60",
        'k' => "M0 60L26 10L3 76M10 59Q44 26 28 52L14 60Q23 89 41 59",
        _ => throw new ArgumentOutOfRangeException(nameof(c))
    };
}

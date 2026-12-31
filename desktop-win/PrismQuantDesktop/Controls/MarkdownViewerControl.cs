using System.Text;
using System.Text.RegularExpressions;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Documents;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Media;
using PrismQuantDesktop.Services;

namespace PrismQuantDesktop.Controls;

/// <summary>
/// 原生富文本阅读器，支持标题、引用、表格、列表、代码块和复制。
/// 彻底替代裸露原始 Markdown 字符串的纯文本 TextBox。
/// </summary>
public sealed class MarkdownViewerControl : UserControl
{
    private readonly StackPanel _root;
    private readonly ScrollViewer _scroll;
    private string _rawMarkdown = string.Empty;
    private string _filterKeyword = string.Empty;
    private Action<string>? _onCopied;

    public MarkdownViewerControl(Action<string>? onCopied = null)
    {
        _onCopied = onCopied;
        _root = new StackPanel { Spacing = UiScale.Gap, Margin = new Thickness(4, 2, 12, 16) };
        _scroll = new ScrollViewer
        {
            Content = _root,
            HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled,
        };
        Content = _scroll;
    }

    public void SetOnCopied(Action<string> cb) => _onCopied = cb;

    public void RenderMarkdown(string markdown, string filterKeyword = "")
    {
        _rawMarkdown = markdown ?? string.Empty;
        _filterKeyword = (filterKeyword ?? string.Empty).Trim();
        Rebuild();
    }

    public void ApplyFilter(string keyword)
    {
        _filterKeyword = (keyword ?? string.Empty).Trim();
        Rebuild();
    }

    /// <summary>将后端结构化 cli_commands 渲染为分组可视化一键复制命令卡片。</summary>
    public void RenderCliCommandGroups(List<(string GroupTitle, List<(string Cmd, string Desc)> Items)> groups, string filterKeyword = "")
    {
        _root.Children.Clear();
        string q = (filterKeyword ?? string.Empty).Trim();
        int shown = 0;

        foreach (var (groupTitle, items) in groups)
        {
            var matched = string.IsNullOrEmpty(q)
                ? items
                : items.Where(x => x.Cmd.Contains(q, StringComparison.OrdinalIgnoreCase)
                                   || x.Desc.Contains(q, StringComparison.OrdinalIgnoreCase)
                                   || groupTitle.Contains(q, StringComparison.OrdinalIgnoreCase)).ToList();
            if (matched.Count == 0) continue;

            _root.Children.Add(MakeHeading(groupTitle, 2));
            foreach (var (cmd, desc) in matched)
            {
                shown++;
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = UiScale.Inset };
                var leftSp = new StackPanel { Spacing = UiScale.Unit, VerticalAlignment = VerticalAlignment.Center };
                leftSp.Children.Add(new TextBlock
                {
                    Text = desc,
                    FontSize = UiScale.Body,
                    FontWeight = FontWeight.Medium,
                    TextWrapping = TextWrapping.Wrap,
                });
                var cmdPill = new Border
                {
                    CornerRadius = UiScale.Small,
                    Padding = new Thickness(9, 5),
                    [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceSubtleBrush"),
                    [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
                    BorderThickness = new Thickness(1),
                    Child = new SelectableTextBlock
                    {
                        Text = cmd,
                        FontSize = UiScale.Caption,
                        Classes = { "mono" },
                        [!TextBlock.ForegroundProperty] = UiFactory.DynRes("AccentBlueTextBrush"),
                        TextWrapping = TextWrapping.Wrap,
                        Tag = "keep_locale",
                    },
                };
                leftSp.Children.Add(cmdPill);

                string capCmd = cmd;
                var copyBtn = new Button
                {
                    Content = LocaleService.T("复制命令", "Copy"),
                    Classes = { "ghost" },
                    Padding = new Thickness(11, 5),
                    FontSize = UiScale.Caption,
                    VerticalAlignment = VerticalAlignment.Center,
                    Cursor = new Cursor(StandardCursorType.Hand),
                };
                copyBtn.Click += async (_, _) => await CopyTextAsync(capCmd);

                Grid.SetColumn(leftSp, 0);
                Grid.SetColumn(copyBtn, 1);
                row.Children.Add(leftSp);
                row.Children.Add(copyBtn);

                var card = new Border
                {
                    CornerRadius = UiScale.Medium,
                    BorderThickness = new Thickness(1),
                    Padding = new Thickness(14, 10),
                    Child = row,
                };
                card.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
                card.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
                _root.Children.Add(card);
            }
        }

        if (shown == 0)
        {
            _root.Children.Add(new TextBlock
            {
                Text = LocaleService.T("未匹配到相关命令条目，请清空搜索词重试。", "No matching CLI commands found."),
                FontSize = UiScale.Body,
                Classes = { "muted" },
                Margin = new Thickness(4, 16),
            });
        }
        _scroll.ScrollToHome();
    }

    private void Rebuild()
    {
        _root.Children.Clear();
        if (string.IsNullOrWhiteSpace(_rawMarkdown))
        {
            _root.Children.Add(new TextBlock
            {
                Text = LocaleService.T("正在加载使用手册…", "Loading manual..."),
                FontSize = UiScale.Body,
                Classes = { "muted" },
                Margin = new Thickness(4, 16),
            });
            return;
        }

        string[] lines = _rawMarkdown.Replace("\r\n", "\n").Split('\n');
        bool hasFilter = !string.IsNullOrEmpty(_filterKeyword);
        int i = 0;
        int addedBlocks = 0;

        while (i < lines.Length)
        {
            string line = lines[i];
            string trimmed = line.Trim();

            if (string.IsNullOrEmpty(trimmed))
            {
                i++;
                continue;
            }

            // 1. 水平分隔线
            if (trimmed is "---" or "***" or "___")
            {
                if (!hasFilter)
                {
                    var sep = new Border { Height = 1, Margin = new Thickness(0, 4, 0, 4) };
                    sep.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
                    _root.Children.Add(sep);
                }
                i++;
                continue;
            }

            // 2. 代码块 ```...```
            if (trimmed.StartsWith("```", StringComparison.Ordinal))
            {
                string lang = trimmed.Length > 3 ? trimmed[3..].Trim() : "";
                var sb = new StringBuilder();
                i++;
                while (i < lines.Length && !lines[i].TrimStart().StartsWith("```", StringComparison.Ordinal))
                {
                    if (sb.Length > 0) sb.AppendLine();
                    sb.Append(lines[i]);
                    i++;
                }
                if (i < lines.Length) i++;
                string code = sb.ToString();
                if (!hasFilter || code.Contains(_filterKeyword, StringComparison.OrdinalIgnoreCase))
                {
                    _root.Children.Add(MakeCodeBlock(code, lang));
                    addedBlocks++;
                }
                continue;
            }

            // 3. 标题 H1 / H2 / H3 / H4
            if (trimmed.StartsWith('#'))
            {
                int lvl = 0;
                while (lvl < trimmed.Length && lvl < 4 && trimmed[lvl] == '#') lvl++;
                if (lvl > 0 && lvl < trimmed.Length && trimmed[lvl] == ' ')
                {
                    string hText = trimmed[(lvl + 1)..].Trim();
                    if (!hasFilter || hText.Contains(_filterKeyword, StringComparison.OrdinalIgnoreCase))
                    {
                        _root.Children.Add(MakeHeading(hText, lvl));
                        addedBlocks++;
                    }
                    i++;
                    continue;
                }
            }

            // 4. 引用块 > ...
            if (trimmed.StartsWith('>'))
            {
                var qLines = new List<string>();
                while (i < lines.Length && lines[i].TrimStart().StartsWith('>'))
                {
                    string ql = lines[i].TrimStart();
                    qLines.Add(ql.Length > 1 && ql[1] == ' ' ? ql[2..] : ql[1..]);
                    i++;
                }
                if (qLines.Count > 1)
                    qLines[0] = qLines[0] switch
                    {
                        "[!NOTE]" => "提示", "[!TIP]" => "技巧", "[!IMPORTANT]" => "重要",
                        "[!WARNING]" => "警告", "[!CAUTION]" => "注意", _ => qLines[0],
                    };
                string qText = string.Join("\n", qLines);
                if (!hasFilter || qText.Contains(_filterKeyword, StringComparison.OrdinalIgnoreCase))
                {
                    _root.Children.Add(MakeQuoteBlock(qText));
                    addedBlocks++;
                }
                continue;
            }

            // 5. Markdown 表格 | ... |
            if (trimmed.StartsWith('|') && i + 1 < lines.Length && lines[i + 1].Trim().StartsWith('|') && lines[i + 1].Contains("---"))
            {
                var tableLines = new List<string>();
                while (i < lines.Length && lines[i].Trim().StartsWith('|'))
                {
                    tableLines.Add(lines[i].Trim());
                    i++;
                }
                string joined = string.Join("\n", tableLines);
                if (!hasFilter || joined.Contains(_filterKeyword, StringComparison.OrdinalIgnoreCase))
                {
                    var tbl = MakeTableBlock(tableLines);
                    if (tbl != null)
                    {
                        _root.Children.Add(tbl);
                        addedBlocks++;
                    }
                }
                continue;
            }

            // 6. 列表项 (- / * / 1.)
            if (Regex.IsMatch(trimmed, @"^([-*•]|\d+\.)\s+"))
            {
                var listSp = new StackPanel { Spacing = UiScale.Unit, Margin = new Thickness(4, 2, 0, 2) };
                int listMatches = 0;
                while (i < lines.Length && Regex.IsMatch(lines[i].Trim(), @"^([-*•]|\d+\.)\s+"))
                {
                    string itemLine = lines[i].Trim();
                    var m = Regex.Match(itemLine, @"^([-*•]|\d+\.)\s+(.*)$");
                    string marker = m.Groups[1].Value;
                    string body = m.Groups[2].Value;
                    if (!hasFilter || body.Contains(_filterKeyword, StringComparison.OrdinalIgnoreCase))
                    {
                        var row = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = UiScale.Gap };
                        var dot = new TextBlock
                        {
                            Text = marker is "-" or "*" ? "•" : marker,
                            FontSize = UiScale.Body,
                            FontWeight = FontWeight.Bold,
                            [!TextBlock.ForegroundProperty] = UiFactory.DynRes("AccentBlueTextBrush"),
                            VerticalAlignment = VerticalAlignment.Top,
                            Margin = new Thickness(0, 1, 0, 0),
                        };
                        var tb = BuildInlineTextBlock(body, UiScale.Body);
                        Grid.SetColumn(dot, 0);
                        Grid.SetColumn(tb, 1);
                        row.Children.Add(dot);
                        row.Children.Add(tb);
                        listSp.Children.Add(row);
                        listMatches++;
                    }
                    i++;
                }
                if (listMatches > 0)
                {
                    _root.Children.Add(listSp);
                    addedBlocks++;
                }
                continue;
            }

            // 7. 普通段落（合并相邻非空普通行）
            var pSb = new StringBuilder();
            while (i < lines.Length)
            {
                string cur = lines[i].Trim();
                if (pSb.Length > 0 && (string.IsNullOrEmpty(cur)
                    || cur.StartsWith('#')
                    || cur.StartsWith('>')
                    || cur.StartsWith("```", StringComparison.Ordinal)
                    || cur.StartsWith('|')
                    || cur is "---" or "***" or "___"
                    || Regex.IsMatch(cur, @"^([-*•]|\d+\.)\s+")))
                    break;
                if (pSb.Length > 0) pSb.Append(' ');
                pSb.Append(cur);
                i++;
            }
            string para = pSb.ToString();
            if (!string.IsNullOrWhiteSpace(para) && (!hasFilter || para.Contains(_filterKeyword, StringComparison.OrdinalIgnoreCase)))
            {
                _root.Children.Add(BuildInlineTextBlock(para, UiScale.Body));
                addedBlocks++;
            }
        }

        if (addedBlocks == 0)
        {
            _root.Children.Add(new TextBlock
            {
                Text = LocaleService.T($"未找到包含「{_filterKeyword}」的段落，请清空检索关键词。", $"No sections matching '{_filterKeyword}'."),
                FontSize = UiScale.Body,
                Classes = { "muted" },
                Margin = new Thickness(4, 16),
            });
        }

        _scroll.ScrollToHome();
    }

    private static Control MakeHeading(string text, int level)
    {
        string clean = StripInlineMarkers(text);
        if (level == 1)
            return new TextBlock
            {
                Text = clean, FontSize = UiScale.Value, FontWeight = FontWeight.SemiBold,
                TextWrapping = TextWrapping.Wrap, Margin = new Thickness(0, UiScale.Unit),
            };
        if (level == 2)
        {
            var sp = new StackPanel { Spacing = UiScale.Unit, Margin = new Thickness(0, 10, 0, 2) };
            sp.Children.Add(new TextBlock
            {
                Text = clean,
                FontSize = UiScale.Heading,
                FontWeight = FontWeight.SemiBold,
                [!TextBlock.ForegroundProperty] = UiFactory.DynRes("AccentBlueTextBrush"),
                TextWrapping = TextWrapping.Wrap,
            });
            var line = new Border { Height = 1 };
            line.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
            sp.Children.Add(line);
            return sp;
        }
        return new TextBlock
        {
            Text = clean,
            FontSize = UiScale.Label,
            FontWeight = FontWeight.SemiBold,
            Margin = new Thickness(0, 6, 0, 0),
            TextWrapping = TextWrapping.Wrap,
        };
    }

    private static Border MakeQuoteBlock(string text)
    {
        var sp = new StackPanel { Spacing = UiScale.Unit };
        foreach (var ln in text.Split('\n'))
        {
            if (string.IsNullOrWhiteSpace(ln)) continue;
            sp.Children.Add(BuildInlineTextBlock(ln.Trim(), UiScale.Body));
        }
        return new Border
        {
            CornerRadius = new CornerRadius(0, 8, 8, 0),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("AccentBlueBrush"),
            BorderThickness = new Thickness(3, 0, 0, 0),
            [!Border.BackgroundProperty] = UiFactory.DynRes("AccentBlueBgBrush"),
            Padding = UiScale.TabPadding,
            Margin = new Thickness(0, 2),
            Child = sp,
        };
    }

    private Border MakeCodeBlock(string code, string lang)
    {
        var topRow = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), Margin = new Thickness(0, 0, 0, 6) };
        var langLbl = new TextBlock
        {
            Text = string.IsNullOrWhiteSpace(lang) ? "CODE" : lang.ToUpperInvariant(),
            FontSize = UiScale.Micro,
            FontWeight = FontWeight.SemiBold,
            Classes = { "caption", "mono" },
            VerticalAlignment = VerticalAlignment.Center,
            Tag = "keep_locale",
        };
        var copyBtn = new Button
        {
            Content = LocaleService.T("复制", "Copy"),
            Classes = { "ghost" },
            Padding = new Thickness(8, 2),
            FontSize = UiScale.Micro,
            Cursor = new Cursor(StandardCursorType.Hand),
        };
        copyBtn.Click += async (_, _) => await CopyTextAsync(code);
        Grid.SetColumn(langLbl, 0);
        Grid.SetColumn(copyBtn, 1);
        topRow.Children.Add(langLbl);
        topRow.Children.Add(copyBtn);

        var body = new SelectableTextBlock
        {
            Text = code,
            FontSize = UiScale.Caption,
            Classes = { "mono" },
            [!TextBlock.ForegroundProperty] = UiFactory.DynRes("TextPrimaryBrush"),
            TextWrapping = TextWrapping.Wrap,
            Tag = "keep_locale",
        };

        var sp = new StackPanel();
        sp.Children.Add(topRow);
        sp.Children.Add(body);
        return new Border
        {
            CornerRadius = UiScale.Medium,
            [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceSubtleBrush"),
            [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderStrongBrush"),
            BorderThickness = new Thickness(1),
            Padding = UiScale.TabPadding,
            Margin = new Thickness(0, 2),
            Child = sp,
        };
    }

    private Border? MakeTableBlock(List<string> rawLines)
    {
        if (rawLines.Count < 2) return null;
        static string[] SplitRow(string line)
            => line.Trim().Trim('|').Split('|').Select(s => s.Trim()).ToArray();

        var headers = SplitRow(rawLines[0]);
        if (headers.Length == 0) return null;

        var dataRows = new List<string[]>();
        for (int r = 2; r < rawLines.Count; r++)
        {
            var cols = SplitRow(rawLines[r]);
            if (cols.Length > 0) dataRows.Add(cols);
        }

        var grid = new Grid();
        for (int c = 0; c < headers.Length; c++)
            grid.ColumnDefinitions.Add(new ColumnDefinition(c == 0 ? new GridLength(1.1, GridUnitType.Star) : new GridLength(1.3, GridUnitType.Star)));

        grid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
        for (int c = 0; c < headers.Length; c++)
        {
            var hdrCell = new Border
            {
                Padding = UiScale.TabPadding,
                [!Border.BackgroundProperty] = UiFactory.DynRes("SurfaceElevatedBrush"),
                [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
                BorderThickness = new Thickness(0, 0, c < headers.Length - 1 ? 1 : 0, 1),
                Child = new TextBlock
                {
                    Text = StripInlineMarkers(headers[c]),
                    FontSize = UiScale.Caption,
                    FontWeight = FontWeight.SemiBold,
                    TextWrapping = TextWrapping.Wrap,
                },
            };
            Grid.SetRow(hdrCell, 0);
            Grid.SetColumn(hdrCell, c);
            grid.Children.Add(hdrCell);
        }

        for (int r = 0; r < dataRows.Count; r++)
        {
            grid.RowDefinitions.Add(new RowDefinition(GridLength.Auto));
            bool zebra = r % 2 == 1;
            var cols = dataRows[r];
            for (int c = 0; c < headers.Length; c++)
            {
                string val = c < cols.Length ? cols[c] : "";
                var cell = new Border
                {
                    Padding = UiScale.TabPadding,
                    [!Border.BackgroundProperty] = UiFactory.DynRes(zebra ? "SurfaceSubtleBrush" : "SurfaceCardBrush"),
                    [!Border.BorderBrushProperty] = UiFactory.DynRes("BorderSubtleBrush"),
                    BorderThickness = new Thickness(0, 0, c < headers.Length - 1 ? 1 : 0, r < dataRows.Count - 1 ? 1 : 0),
                    Child = BuildInlineTextBlock(val, UiScale.Caption),
                };
                Grid.SetRow(cell, r + 1);
                Grid.SetColumn(cell, c);
                grid.Children.Add(cell);
            }
        }

        var wrap = new Border
        {
            CornerRadius = UiScale.Medium,
            BorderThickness = new Thickness(1),
            ClipToBounds = true,
            Margin = new Thickness(0, 2),
            Child = grid,
        };
        wrap.Bind(Border.BackgroundProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("SurfaceCardBrush"));
        wrap.Bind(Border.BorderBrushProperty, new Avalonia.Markup.Xaml.MarkupExtensions.DynamicResourceExtension("BorderSubtleBrush"));
        return wrap;
    }

    private static TextBlock BuildInlineTextBlock(string text, double fontSize)
    {
        var tb = new TextBlock
        {
            FontSize = fontSize,
            LineHeight = fontSize * 1.55,
            TextWrapping = TextWrapping.Wrap,
        };
        tb.Inlines ??= new InlineCollection();

        // 依次匹配 `code` 与 **bold**
        int pos = 0;
        foreach (Match m in Regex.Matches(text, @"(`[^`]+`|\*\*[^*]+\*\*)"))
        {
            if (m.Index > pos)
                tb.Inlines.Add(new Run(text[pos..m.Index]));
            string tok = m.Value;
            if (tok.StartsWith('`') && tok.EndsWith('`') && tok.Length >= 2)
            {
                tb.Inlines.Add(new Run(" " + tok[1..^1] + " ")
                {
                    [!Run.ForegroundProperty] = UiFactory.DynRes("AccentBlueTextBrush"),
                    FontFamily = new FontFamily("Cascadia Mono, Consolas"),
                    FontSize = fontSize,
                });
            }
            else if (tok.StartsWith("**") && tok.EndsWith("**") && tok.Length >= 4)
            {
                tb.Inlines.Add(new Run(Regex.Replace(tok[2..^2], @"`([^`]+)`", "$1"))
                {
                    FontWeight = FontWeight.SemiBold,
                });
            }
            pos = m.Index + m.Length;
        }
        if (pos < text.Length)
            tb.Inlines.Add(new Run(text[pos..]));
        return tb;
    }

    private static string StripInlineMarkers(string s)
        => s.Replace("**", "").Replace("`", "").Trim();

    private async Task CopyTextAsync(string text)
    {
        try
        {
            var tl = TopLevel.GetTopLevel(this);
            if (tl?.Clipboard != null)
            {
                await tl.Clipboard.SetTextAsync(text);
                _onCopied?.Invoke(LocaleService.T("已复制到剪贴板", "Copied to clipboard"));
            }
        }
        catch { }
    }
}

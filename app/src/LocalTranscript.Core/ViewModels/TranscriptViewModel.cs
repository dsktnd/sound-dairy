using System.Collections.ObjectModel;
using System.Text;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Mvvm;

namespace LocalTranscript.Core.ViewModels;

public enum TranscriptDisplay
{
    Both,       // 原文＋訳文
    Translation, // 訳文のみ
    Original,   // 原文のみ
}

/// <summary>本文の 1 行（1 発話）。暫定から確定まで同じ行を更新する。</summary>
public sealed class TranscriptLine : ObservableObject
{
    private string _text = "";
    private string? _translation;
    private string _status = "";
    private string _translationStatus = "";
    private bool _isFinal;
    private bool _languageUncertain;

    public required string UtteranceId { get; init; }
    public required string Source { get; init; }
    public required string SourceLabel { get; init; }
    public required string Time { get; init; }
    public required double TStart { get; init; }

    public int Revision { get; set; } = -1;
    public int TranslationRevision { get; set; } = -1;
    public bool HasFinalTranslation { get; set; }

    public string Text { get => _text; set => Set(ref _text, value); }
    public string? Translation { get => _translation; set => Set(ref _translation, value); }
    public bool IsFinal { get => _isFinal; set => Set(ref _isFinal, value); }
    public bool LanguageUncertain { get => _languageUncertain; set => Set(ref _languageUncertain, value); }

    /// <summary>「認識中」など。確定後は空。</summary>
    public string Status { get => _status; set => Set(ref _status, value); }

    /// <summary>「暫定」「翻訳中」「再試行」。確定訳が届いたら空。</summary>
    public string TranslationStatus { get => _translationStatus; set => Set(ref _translationStatus, value); }
}

/// <summary>リアルタイム画面の本文（UI-01, TR-02）。エンジンのイベントを行に反映する。</summary>
public sealed class TranscriptViewModel : ObservableObject
{
    private readonly Dictionary<string, TranscriptLine> _byId = new();
    private TranscriptDisplay _display = TranscriptDisplay.Both;

    public ObservableCollection<TranscriptLine> Lines { get; } = new();

    public TranscriptDisplay Display
    {
        get => _display;
        set
        {
            if (Set(ref _display, value))
            {
                Raise(nameof(ShowOriginal));
                Raise(nameof(ShowTranslation));
            }
        }
    }

    public static IReadOnlyList<LocalTranscript.Core.Services.Options.Choice> DisplayChoices { get; } =
    [
        new("Both", "原文＋訳文"),
        new("Translation", "訳文のみ"),
        new("Original", "原文のみ"),
    ];

    public LocalTranscript.Core.Services.Options.Choice DisplayChoice
    {
        get => DisplayChoices.First(c => c.Value == _display.ToString());
        set
        {
            Display = Enum.Parse<TranscriptDisplay>(value.Value);
            Raise(nameof(DisplayChoice));
        }
    }

    public bool ShowOriginal => _display != TranscriptDisplay.Translation;
    public bool ShowTranslation => _display != TranscriptDisplay.Original;

    /// <summary>新しい行が追加された（自動スクロール用）。</summary>
    public event EventHandler<TranscriptLine>? LineAdded;

    public void Clear()
    {
        Lines.Clear();
        _byId.Clear();
    }

    /// <summary>本文に関係するイベントなら反映して true を返す。</summary>
    public bool Apply(EngineEvent e)
    {
        switch (e.Type)
        {
            case "interim":
            {
                var line = GetOrAdd(e);
                var rev = e.Int("revision");
                if (line.IsFinal || rev < line.Revision) return true; // 古い暫定文で上書きしない
                line.Revision = rev;
                line.Text = e.Str("text") ?? "";
                line.Status = "認識中";
                return true;
            }
            case "final":
            {
                var line = GetOrAdd(e);
                line.Revision = Math.Max(line.Revision, e.Int("revision"));
                line.IsFinal = true;
                line.Text = e.Str("text") ?? "";
                line.Status = "";
                line.LanguageUncertain = e.Bool("language_uncertain");
                if (!line.HasFinalTranslation)
                    line.TranslationStatus = e.Str("translation") ?? (line.Translation is null ? "" : line.TranslationStatus);
                return true;
            }
            case "discard":
            {
                var id = e.Str("utterance_id");
                if (id is not null && _byId.TryGetValue(id, out var line) && !line.IsFinal)
                {
                    Lines.Remove(line);
                    _byId.Remove(id);
                }
                return true;
            }
            case "translation":
            {
                if (!TryGet(e, out var line)) return true;
                var rev = e.Int("revision");
                if (e.Bool("provisional"))
                {
                    // 確定訳が出た後の仮訳、または古い仮訳は捨てる
                    if (line.HasFinalTranslation || rev < line.TranslationRevision) return true;
                    line.TranslationRevision = rev;
                    line.Translation = e.Str("text");
                    line.TranslationStatus = "暫定";
                }
                else
                {
                    line.HasFinalTranslation = true;
                    line.TranslationRevision = int.MaxValue;
                    line.Translation = e.Str("text");
                    line.TranslationStatus = "";
                }
                return true;
            }
            case "translation_failed":
            {
                if (TryGet(e, out var line) && !line.HasFinalTranslation) line.TranslationStatus = "再試行";
                return true;
            }
            default:
                return false;
        }
    }

    private bool TryGet(EngineEvent e, out TranscriptLine line)
    {
        line = null!;
        var id = e.Str("utterance_id");
        return id is not null && _byId.TryGetValue(id, out line!);
    }

    private TranscriptLine GetOrAdd(EngineEvent e)
    {
        var id = e.Str("utterance_id") ?? Guid.NewGuid().ToString("N");
        if (_byId.TryGetValue(id, out var line)) return line;
        line = new TranscriptLine
        {
            UtteranceId = id,
            Source = e.Str("source") ?? "",
            SourceLabel = e.Str("source_label") ?? e.Str("source") ?? "",
            Time = e.Str("time") ?? "",
            TStart = e.Num("t_start"),
        };
        _byId[id] = line;
        // 発話開始時刻順。同時刻はマイクを先に（IN-02）
        var index = Lines.Count;
        while (index > 0 && Compare(Lines[index - 1], line) > 0) index--;
        Lines.Insert(index, line);
        LineAdded?.Invoke(this, line);
        return line;
    }

    private static int Compare(TranscriptLine a, TranscriptLine b)
    {
        var c = a.TStart.CompareTo(b.TStart);
        return c != 0 ? c : SourceRank(a.Source).CompareTo(SourceRank(b.Source));
    }

    private static int SourceRank(string s) => s switch { "mic" => 0, "pc" => 1, _ => 2 };

    /// <summary>「全文をコピー」用。確定した行だけ。</summary>
    public string ToPlainText()
    {
        var sb = new StringBuilder();
        foreach (var l in Lines.Where(l => l.IsFinal))
        {
            sb.Append('[').Append(l.Time).Append("] ").Append(l.SourceLabel).Append('　').AppendLine(l.Text);
            if (l.Translation is not null && l.HasFinalTranslation) sb.Append("　→ ").AppendLine(l.Translation);
        }
        return sb.ToString();
    }
}

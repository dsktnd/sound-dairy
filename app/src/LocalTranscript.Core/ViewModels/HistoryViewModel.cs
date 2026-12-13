using System.Collections.ObjectModel;
using System.Text;
using System.Text.Json;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.Mvvm;
using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.ViewModels;

public sealed record RecordItem(string Id, string Name, string Kind, string CreatedAt, string Status, string Folder)
{
    public string KindLabel => Kind == "live" ? "ライブ" : "ファイル";

    public string StatusLabel => Status switch
    {
        "completed" => "完了",
        "interrupted" => "中断",
        "incomplete" => "未完了",
        "running" => "記録中",
        "paused" => "一時停止",
        "processing" => "処理中",
        "held" => "保留",
        _ => Status,
    };

    public string Date => CreatedAt.Replace('T', ' ');
}

/// <summary>要約の根拠となった発言の時刻。押すと対応する本文に移動する（OUT-03）。</summary>
public sealed record TimeRef(int Section, string Time)
{
    public override string ToString() => Time;
}

public sealed class SummaryItem(string text, IReadOnlyList<TimeRef> times)
{
    public string Text { get; } = text;
    public IReadOnlyList<TimeRef> Times { get; } = times;
}

public sealed class SectionView
{
    public required int Index { get; init; }
    public required string Title { get; init; }
    public required string Note { get; init; }
    public required string SummaryStatus { get; init; }
    public required IReadOnlyList<UtteranceView> Utterances { get; init; }
    public required IReadOnlyDictionary<string, IReadOnlyList<SummaryItem>> Summary { get; init; }
    public bool HasSummary => Summary.Count > 0;
}

public sealed class UtteranceView
{
    public required string Id { get; init; }
    public required int Section { get; init; }
    public required string Time { get; init; }
    public required string SourceLabel { get; init; }
    public required string Text { get; init; }
    public string? Translation { get; init; }
    public string TranslationStatus { get; init; } = "";
    public bool LanguageUncertain { get; init; }
}

/// <summary>履歴画面（UI-03）。日付順の一覧、記録名・本文の検索、区間別の全文・対訳・要約。</summary>
public sealed class HistoryViewModel : ObservableObject
{
    public static readonly string[] SummaryKeys = ["要点", "決定事項", "対応事項", "未決事項"];

    private readonly IEngine _engine;
    private readonly IDialogs _dialogs;
    private string _search = "";
    private RecordItem? _selected;
    private string _detailTitle = "";
    private string _detailStatus = "";
    private string _message = "";
    private string _pendingSelect = "";

    public HistoryViewModel(IEngine engine, IDialogs dialogs)
    {
        _engine = engine;
        _dialogs = dialogs;
        Action<Exception> onError = e => Message = e.Message;
        SearchCommand = new AsyncCommand(RefreshAsync, null, onError);
        CopyAllCommand = new RelayCommand(() => _dialogs.CopyText(FullText()), () => _selected is not null);
        ExportCommand = new AsyncCommand(ExportAsync, () => _selected is not null, onError);
        RerunSummaryCommand = new AsyncCommand(RerunSummaryAsync, () => _selected is not null, onError);
        DeleteCommand = new AsyncCommand(DeleteAsync, () => _selected is not null, onError);
        OpenFolderCommand = new RelayCommand(() => _dialogs.OpenFolder(_selected!.Folder), () => _selected is not null);
    }

    public ObservableCollection<RecordItem> Records { get; } = new();
    public ObservableCollection<SectionView> Sections { get; } = new();
    public AsyncCommand SearchCommand { get; }
    public RelayCommand CopyAllCommand { get; }
    public AsyncCommand ExportCommand { get; }
    public AsyncCommand RerunSummaryCommand { get; }
    public AsyncCommand DeleteCommand { get; }
    public RelayCommand OpenFolderCommand { get; }

    public string SearchText { get => _search; set => Set(ref _search, value); }
    public string DetailTitle { get => _detailTitle; private set => Set(ref _detailTitle, value); }
    public string DetailStatus { get => _detailStatus; private set => Set(ref _detailStatus, value); }
    public string Message { get => _message; private set => Set(ref _message, value); }

    public RecordItem? Selected
    {
        get => _selected;
        set
        {
            if (!Set(ref _selected, value)) return;
            CopyAllCommand.RaiseCanExecuteChanged();
            ExportCommand.RaiseCanExecuteChanged();
            RerunSummaryCommand.RaiseCanExecuteChanged();
            DeleteCommand.RaiseCanExecuteChanged();
            OpenFolderCommand.RaiseCanExecuteChanged();
            _ = LoadDetailAsync();
        }
    }

    public async Task RefreshAsync()
    {
        var keep = _pendingSelect.Length > 0 ? _pendingSelect : _selected?.Id;
        _pendingSelect = "";
        var r = await _engine.SendAsync("history", new Dictionary<string, object?>
        {
            ["query"] = string.IsNullOrWhiteSpace(SearchText) ? null : SearchText,
        });
        Records.Clear();
        foreach (var x in r.EnumerateArray())
            Records.Add(new RecordItem(S(x, "id"), S(x, "name"), S(x, "kind"), S(x, "created_at"), S(x, "status"),
                S(x, "folder")));
        var sel = Records.FirstOrDefault(x => x.Id == keep);
        if (sel is null)
        {
            _selected = null;
            Raise(nameof(Selected));
            Sections.Clear();
            DetailTitle = "";
            DetailStatus = "";
        }
        else if (!ReferenceEquals(sel, _selected))
        {
            Selected = sel;
        }
    }

    /// <summary>ファイル変換の完了後などに、指定の記録を開く。</summary>
    public async Task OpenRecordAsync(string recordId)
    {
        _pendingSelect = recordId;
        SearchText = "";
        await RefreshAsync();
    }

    public async Task LoadDetailAsync()
    {
        Sections.Clear();
        if (_selected is null) return;
        var d = await _engine.SendAsync("record", new Dictionary<string, object?> { ["record_id"] = _selected.Id });
        DetailTitle = S(d, "name");
        DetailStatus = _selected.StatusLabel +
                       (d.TryGetProperty("message", out var m) && m.ValueKind == JsonValueKind.String ? "　" + m.GetString() : "");
        var utts = d.GetProperty("utterances").EnumerateArray().ToList();
        foreach (var s in d.GetProperty("sections").EnumerateArray())
        {
            var idx = s.GetProperty("idx").GetInt32();
            var summary = new Dictionary<string, IReadOnlyList<SummaryItem>>();
            if (s.TryGetProperty("summary", out var sum) && sum.ValueKind == JsonValueKind.Object)
                foreach (var key in SummaryKeys)
                    summary[key] = sum.TryGetProperty(key, out var items)
                        ? items.EnumerateArray().Select(i => new SummaryItem(S(i, "text"),
                            i.GetProperty("times").EnumerateArray().Select(t => new TimeRef(idx, t.GetString() ?? "")).ToList()))
                            .ToList()
                        : [];
            Sections.Add(new SectionView
            {
                Index = idx,
                Title = $"区間 {idx:00}　{S(s, "range")}",
                Note = S(s, "note"),
                SummaryStatus = S(s, "summary_status") switch
                {
                    "done" => "AI生成・要確認",
                    "pending" or "running" => "要約待ち",
                    "failed" => "要約失敗: " + S(s, "summary_error"),
                    _ => "",
                },
                Summary = summary,
                Utterances = utts.Where(u => u.GetProperty("section").GetInt32() == idx).Select(u => new UtteranceView
                {
                    Id = S(u, "id"),
                    Section = idx,
                    Time = S(u, "time"),
                    SourceLabel = S(u, "source_label"),
                    Text = S(u, "text"),
                    Translation = u.TryGetProperty("translation", out var t) && t.ValueKind == JsonValueKind.String
                        ? t.GetString()
                        : null,
                    TranslationStatus = S(u, "translation_status") switch
                    {
                        "pending" => "翻訳待ち",
                        "failed" => "翻訳失敗",
                        _ => "",
                    },
                    LanguageUncertain = u.TryGetProperty("language_uncertain", out var lu) && lu.ValueKind == JsonValueKind.True,
                }).ToList(),
            });
        }
    }

    /// <summary>言語の修正後に、その文から再翻訳する（TR-01）。</summary>
    public async Task RetranslateAsync(string utteranceId, string language)
    {
        try
        {
            await _engine.SendAsync("retranslate", new Dictionary<string, object?>
            {
                ["utterance_id"] = utteranceId,
                ["language"] = language,
            });
            Message = language == "ja" ? "日本語として再翻訳しました" : "英語として再翻訳しました";
            await LoadDetailAsync();
        }
        catch (Exception e)
        {
            Message = e.Message;
        }
    }

    private string FullText()
    {
        var sb = new StringBuilder();
        foreach (var s in Sections)
        {
            sb.AppendLine(s.Title);
            foreach (var u in s.Utterances) sb.AppendLine($"[{u.Time}] {u.SourceLabel}　{u.Text}");
            sb.AppendLine();
        }
        return sb.ToString();
    }

    private async Task ExportAsync()
    {
        var r = await _engine.SendAsync("export", new Dictionary<string, object?> { ["record_id"] = _selected!.Id });
        Message = $"{r.GetArrayLength()} 件のファイルを出力し直しました";
    }

    private async Task RerunSummaryAsync()
    {
        var r = await _engine.SendAsync("rerun_summary", new Dictionary<string, object?> { ["record_id"] = _selected!.Id });
        Message = r.GetInt32() == 0 ? "再実行が必要な要約はありません" : $"{r.GetInt32()} 区間の要約を再実行します";
        await LoadDetailAsync();
    }

    /// <summary>削除前に対象の生成ファイルを表示し、確認後に削除する。入力元の録音ファイルは削除しない。</summary>
    private async Task DeleteAsync()
    {
        var id = _selected!.Id;
        var files = await _engine.SendAsync("delete_preview", new Dictionary<string, object?> { ["record_id"] = id });
        var list = string.Join("\n", files.EnumerateArray().Select(f => "・" + f.GetString()));
        if (!_dialogs.Confirm("記録の削除",
                $"「{_selected.Name}」を削除します。次の生成ファイルも削除されます（入力元の録音ファイルは削除しません）。\n\n{list}"))
            return;
        await _engine.SendAsync("delete", new Dictionary<string, object?> { ["record_id"] = id });
        Message = "削除しました";
        await RefreshAsync();
    }

    public void OnEngineEvent(EngineEvent e)
    {
        var rid = e.Str("record_id");
        if (e.Type is "record_finished" or "recovered")
            _ = SafeRefresh();
        else if (rid is not null && rid == _selected?.Id && e.Type is "summary_done" or "summary_failed" or "translation")
            _ = SafeLoad();
    }

    private async Task SafeRefresh()
    {
        try { await RefreshAsync(); } catch (Exception e) { Message = e.Message; }
    }

    private async Task SafeLoad()
    {
        try { await LoadDetailAsync(); } catch (Exception e) { Message = e.Message; }
    }

    private static string S(JsonElement e, string name) =>
        e.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() ?? "" : "";
}

using System.Text.Json;
using LocalTranscript.Core.Engine;
using LocalTranscript.Core.ViewModels;

namespace LocalTranscript.Core.Tests;

public class TranscriptTests
{
    private static EngineEvent Ev(object o) => new(JsonSerializer.SerializeToElement(o));

    private static object Utt(string type, string id, int rev, string text, string source = "mic", double t = 1,
        object? extra = null)
    {
        var d = new Dictionary<string, object?>
        {
            ["type"] = type, ["utterance_id"] = id, ["revision"] = rev, ["text"] = text, ["source"] = source,
            ["source_label"] = source == "mic" ? "マイク" : "PC音声", ["t_start"] = t, ["time"] = "09:12:04",
        };
        if (extra is Dictionary<string, object?> x)
            foreach (var (k, v) in x) d[k] = v;
        return d;
    }

    [Fact]
    public void Interim_then_final_updates_the_same_line()
    {
        var vm = new TranscriptViewModel();
        vm.Apply(Ev(Utt("interim", "a", 1, "図面を")));
        Assert.Equal("認識中", vm.Lines.Single().Status);
        vm.Apply(Ev(Utt("final", "a", 3, "図面を金曜までに送ります。", extra: new Dictionary<string, object?> { ["translation"] = "翻訳中" })));
        vm.Apply(Ev(Utt("interim", "a", 2, "古い暫定文"))); // 遅れて届いた古い暫定文
        var line = vm.Lines.Single();
        Assert.True(line.IsFinal);
        Assert.Equal("図面を金曜までに送ります。", line.Text);
        Assert.Equal("", line.Status);
        Assert.Equal("翻訳中", line.TranslationStatus);
    }

    [Fact]
    public void Stale_provisional_translation_never_overwrites_final()
    {
        var vm = new TranscriptViewModel();
        vm.Apply(Ev(Utt("interim", "a", 2, "x")));
        vm.Apply(Ev(new { type = "translation", utterance_id = "a", revision = 2, text = "prov2", provisional = true }));
        vm.Apply(Ev(new { type = "translation", utterance_id = "a", revision = 1, text = "prov1", provisional = true }));
        Assert.Equal("prov2", vm.Lines[0].Translation);
        Assert.Equal("暫定", vm.Lines[0].TranslationStatus);
        vm.Apply(Ev(new { type = "translation", utterance_id = "a", revision = 3, text = "final", provisional = false }));
        vm.Apply(Ev(new { type = "translation", utterance_id = "a", revision = 4, text = "late", provisional = true }));
        vm.Apply(Ev(new { type = "translation_failed", utterance_id = "a" }));
        Assert.Equal("final", vm.Lines[0].Translation);
        Assert.Equal("", vm.Lines[0].TranslationStatus);
    }

    [Fact]
    public void Lines_are_ordered_by_start_time_with_mic_first()
    {
        var vm = new TranscriptViewModel();
        vm.Apply(Ev(Utt("final", "p", 1, "pc", "pc", 5)));
        vm.Apply(Ev(Utt("final", "late", 1, "late", "mic", 9)));
        vm.Apply(Ev(Utt("final", "m", 1, "mic", "mic", 5)));
        vm.Apply(Ev(Utt("final", "early", 1, "early", "pc", 1)));
        Assert.Equal(["early", "m", "p", "late"], vm.Lines.Select(l => l.UtteranceId));
    }

    [Fact]
    public void Discard_removes_only_unconfirmed_lines_and_failure_shows_retry()
    {
        var vm = new TranscriptViewModel();
        vm.Apply(Ev(Utt("interim", "a", 1, "x")));
        vm.Apply(Ev(new { type = "discard", utterance_id = "a" }));
        Assert.Empty(vm.Lines);
        vm.Apply(Ev(Utt("final", "b", 1, "y")));
        vm.Apply(Ev(new { type = "discard", utterance_id = "b" }));
        vm.Apply(Ev(new { type = "translation_failed", utterance_id = "b" }));
        Assert.Equal("再試行", vm.Lines.Single().TranslationStatus);
    }

    [Fact]
    public void Display_mode_and_copy()
    {
        var vm = new TranscriptViewModel();
        vm.DisplayChoice = TranscriptViewModel.DisplayChoices[1];
        Assert.False(vm.ShowOriginal);
        Assert.True(vm.ShowTranslation);
        vm.Apply(Ev(Utt("interim", "a", 1, "未確定")));
        vm.Apply(Ev(Utt("final", "b", 1, "確定", t: 2)));
        vm.Apply(Ev(new { type = "translation", utterance_id = "b", revision = 1, text = "Done.", provisional = false }));
        var text = vm.ToPlainText();
        Assert.Contains("[09:12:04] マイク　確定", text);
        Assert.Contains("→ Done.", text);
        Assert.DoesNotContain("未確定", text);
    }
}

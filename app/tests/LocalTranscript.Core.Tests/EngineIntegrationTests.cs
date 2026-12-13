using System.Collections.Concurrent;
using LocalTranscript.Core.Engine;

namespace LocalTranscript.Core.Tests;

/// <summary>実際の処理プロセス（Python・デモモード）を子プロセスとして起動して結合を確かめる。</summary>
public class EngineIntegrationTests
{
    private static string? FindPython()
    {
        var env = Environment.GetEnvironmentVariable("SOUND_DAIRY_PYTHON");
        if (env is not null) return env;
        for (var d = new DirectoryInfo(AppContext.BaseDirectory); d is not null; d = d.Parent)
        {
            if (!File.Exists(Path.Combine(d.FullName, "pyproject.toml"))) continue;
            foreach (var p in new[] { ".venv/bin/python", ".venv/Scripts/python.exe" })
                if (File.Exists(Path.Combine(d.FullName, p))) return Path.Combine(d.FullName, p);
        }
        return null;
    }

    [Fact]
    public async Task Live_session_round_trip_with_demo_engine()
    {
        var python = FindPython();
        if (python is null) return; // Python 環境がなければ省略
        var home = Directory.CreateTempSubdirectory("lt-home").FullName;
        var events = new ConcurrentQueue<EngineEvent>();
        await using var client = new EngineClient(EngineLaunchOptions.Resolve(AppContext.BaseDirectory, python, demo: true, home: home));
        client.EventReceived += (_, e) => events.Enqueue(e);
        var ready = await client.StartAsync(TimeSpan.FromSeconds(60));
        Assert.Equal("ready", ready.Type);

        var settings = await client.SendAsync("settings_get");
        Assert.Equal(60, settings.GetProperty("interval_min").GetInt32());

        var start = await client.SendAsync("start_live", new Dictionary<string, object?>
        {
            ["mode"] = "mic",
            ["name"] = "設計定例",
            ["directions"] = new Dictionary<string, string> { ["mic"] = "ja-en" },
        });
        var recordId = start.GetProperty("record_id").GetString();

        // 0.5 秒無音 → 2 秒の音 → 1.5 秒無音（実時間で送る必要はない）
        var pcm = new short[16000 * 4];
        for (var i = 8000; i < 40000; i++) pcm[i] = (short)(12000 * Math.Sin(2 * Math.PI * 220 * i / 16000));
        for (var i = 0; i < pcm.Length; i += 1600) client.SendAudio("mic", pcm.AsSpan(i, 1600));

        var stop = await client.SendAsync("stop_live");
        Assert.Equal(1, stop.GetProperty("utterances").GetInt32());
        var final = events.First(e => e.Type == "final");
        Assert.Equal(recordId, final.Str("record_id"));
        Assert.StartsWith("（デモ）", final.Str("text"));
        Assert.Contains(events, e => e.Type == "translation" && !e.Bool("provisional"));

        var history = await client.SendAsync("history");
        Assert.Equal("設計定例", history[0].GetProperty("name").GetString());
        var detail = await client.SendAsync("record", new Dictionary<string, object?> { ["record_id"] = recordId });
        Assert.StartsWith("[en]", detail.GetProperty("utterances")[0].GetProperty("translation").GetString());

        var ex = await Assert.ThrowsAsync<EngineException>(() => client.SendAsync("no_such_command"));
        Assert.Contains("不明なコマンド", ex.Message);
    }
}

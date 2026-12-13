using System.Text.Json;

namespace LocalTranscript.Core.Engine;

/// <summary>処理プロセスから届いた 1 行分のイベント。</summary>
public sealed class EngineEvent
{
    public EngineEvent(JsonElement root)
    {
        Root = root.Clone();
        Type = Str("type") ?? "";
    }

    public JsonElement Root { get; }
    public string Type { get; }

    public static EngineEvent Parse(string line)
    {
        using var doc = JsonDocument.Parse(line);
        return new EngineEvent(doc.RootElement);
    }

    public bool Has(string name) =>
        Root.TryGetProperty(name, out var v) && v.ValueKind != JsonValueKind.Null;

    public string? Str(string name) =>
        Root.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString() : null;

    public double Num(string name, double fallback = 0) =>
        Root.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetDouble() : fallback;

    public int Int(string name, int fallback = 0) =>
        Root.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.Number ? v.GetInt32() : fallback;

    public bool Bool(string name) =>
        Root.TryGetProperty(name, out var v) && v.ValueKind == JsonValueKind.True;

    public JsonElement? Get(string name) =>
        Root.TryGetProperty(name, out var v) && v.ValueKind != JsonValueKind.Null ? v : null;

    public override string ToString() => Root.GetRawText();
}

/// <summary>コマンドが処理プロセス側で失敗した。Message は利用者向けの理由。</summary>
public sealed class EngineException(string message) : Exception(message);

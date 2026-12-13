using System.Text.Json;

namespace LocalTranscript.Core.Engine;

/// <summary>処理プロセス（sound-dairy serve）への窓口。試験では偽物に差し替える。</summary>
public interface IEngine
{
    /// <summary>応答以外のイベント。読み取り用のスレッドから呼ばれる。</summary>
    event EventHandler<EngineEvent>? EventReceived;

    /// <summary>コマンドを送り、"ok" の result を返す。失敗時は EngineException。</summary>
    Task<JsonElement> SendAsync(string cmd, IReadOnlyDictionary<string, object?>? args = null,
        CancellationToken cancellationToken = default);

    /// <summary>16 kHz・モノラル・16 bit の音声を送る（応答なし）。</summary>
    void SendAudio(string source, ReadOnlySpan<short> pcm16k);
}

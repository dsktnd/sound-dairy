using LocalTranscript.Core.Audio;
using LocalTranscript.Core.Services;
using NAudio.CoreAudioApi;
using NAudio.Wave;

namespace LocalTranscript.App.Audio;

/// <summary>
/// 1 系統の WASAPI 入力（共有モード）。マイクは WasapiCapture、PC 再生音は選択した出力機器の
/// ループバック（WasapiLoopbackCapture）で取得し、16 kHz・モノラル・16 bit に変換して渡す。
/// 原音はファイルに保存しない。
/// </summary>
public sealed class WasapiAudioSource : IAudioSource
{
    private static readonly Guid IeeeFloat = new("00000003-0000-0010-8000-00aa00389b71");

    private readonly MMDevice _device;
    private WasapiCapture? _capture;
    private Pcm16Resampler? _resampler;
    private bool _floatFormat;
    private int _bits;
    private bool _stopping;

    public WasapiAudioSource(string source, MMDevice device)
    {
        Source = source;
        _device = device;
        DeviceName = device.FriendlyName;
    }

    public string Source { get; }
    public string DeviceName { get; }
    public event EventHandler<short[]>? Data;
    public event EventHandler<string>? Failed;

    public void Start()
    {
        _stopping = false;
        _capture = Source == "pc"
            ? new WasapiLoopbackCapture(_device)
            : new WasapiCapture(_device, true, 100);
        var fmt = _capture.WaveFormat;
        _bits = fmt.BitsPerSample;
        _floatFormat = fmt.Encoding == WaveFormatEncoding.IeeeFloat ||
                       (fmt is WaveFormatExtensible ext && ext.SubFormat == IeeeFloat);
        _resampler = new Pcm16Resampler(fmt.SampleRate, fmt.Channels);
        _capture.DataAvailable += OnData;
        _capture.RecordingStopped += OnStopped;
        try
        {
            _capture.StartRecording();
        }
        catch (Exception e)
        {
            throw new InvalidOperationException(Describe(e), e);
        }
    }

    private void OnData(object? sender, WaveInEventArgs e)
    {
        if (e.BytesRecorded == 0 || _resampler is null) return;
        var samples = SampleDecoder.ToFloat(e.Buffer.AsSpan(0, e.BytesRecorded), _bits, _floatFormat);
        var pcm = _resampler.Process(samples);
        if (pcm.Length > 0) Data?.Invoke(this, pcm);
    }

    private void OnStopped(object? sender, StoppedEventArgs e)
    {
        if (!_stopping && e.Exception is not null) Failed?.Invoke(this, Describe(e.Exception));
    }

    private static string Describe(Exception e) => e switch
    {
        UnauthorizedAccessException => "マイクへのアクセスが許可されていません（設定 → プライバシーとセキュリティ → マイク）",
        System.Runtime.InteropServices.COMException c when (uint)c.HResult == 0x88890004 => "機器が切断されました",
        _ => e.Message,
    };

    public void Stop()
    {
        _stopping = true;
        var c = _capture;
        _capture = null;
        if (c is null) return;
        c.DataAvailable -= OnData;
        try
        {
            c.StopRecording();
        }
        catch (Exception)
        {
            // 既に止まっている
        }
        c.Dispose();
    }

    public void Dispose()
    {
        Stop();
        _device.Dispose();
    }
}

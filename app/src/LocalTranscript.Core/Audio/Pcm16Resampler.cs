namespace LocalTranscript.Core.Audio;

/// <summary>
/// WASAPI から届く任意のサンプリング周波数・チャンネル数の音声を、16 kHz・モノラル・16 bit に変換する。
/// ブロックをまたいで状態を持つため、入力 1 系統につき 1 つ使う。
/// </summary>
public sealed class Pcm16Resampler
{
    public const int TargetRate = 16000;

    private readonly int _channels;
    private readonly double _step; // 出力 1 サンプルあたりの入力サンプル数
    private readonly int _avg; // 間引き前の移動平均の長さ（折り返し雑音を抑える）
    private readonly float[] _avgHistory;
    private int _avgPos;
    private double _avgSum;
    private float _last;
    private double _t = 1.0;

    public Pcm16Resampler(int inputRate, int channels)
    {
        if (inputRate <= 0) throw new ArgumentOutOfRangeException(nameof(inputRate));
        if (channels <= 0) throw new ArgumentOutOfRangeException(nameof(channels));
        InputRate = inputRate;
        _channels = channels;
        _step = (double)inputRate / TargetRate;
        _avg = Math.Max(1, (int)Math.Floor(_step));
        _avgHistory = new float[_avg];
    }

    public int InputRate { get; }

    /// <summary>インターリーブされた float（-1～1）を受け取り、変換済みのサンプルを返す。</summary>
    public short[] Process(ReadOnlySpan<float> interleaved)
    {
        var n = interleaved.Length / _channels;
        if (n == 0) return Array.Empty<short>();
        var buf = new float[n + 1];
        buf[0] = _last;
        for (var i = 0; i < n; i++)
        {
            float s = 0;
            for (var c = 0; c < _channels; c++) s += interleaved[i * _channels + c];
            buf[i + 1] = Smooth(s / _channels);
        }

        var outCount = (int)Math.Max(0, Math.Floor((n - _t) / _step) + 1);
        var output = new List<short>(outCount + 1);
        while (_t <= n)
        {
            var i = (int)Math.Floor(_t);
            var frac = (float)(_t - i);
            var v = i + 1 <= n ? buf[i] * (1 - frac) + buf[i + 1] * frac : buf[i];
            output.Add(ToShort(v));
            _t += _step;
        }
        _last = buf[n];
        _t -= n;
        return output.ToArray();
    }

    private float Smooth(float x)
    {
        if (_avg == 1) return x;
        _avgSum += x - _avgHistory[_avgPos];
        _avgHistory[_avgPos] = x;
        _avgPos = (_avgPos + 1) % _avg;
        return (float)(_avgSum / _avg);
    }

    private static short ToShort(float v) => (short)Math.Clamp(MathF.Round(v * 32767f), -32768, 32767);
}

/// <summary>WASAPI のバッファ（16/24/32 bit 整数、32 bit 浮動小数）を float に変換する。</summary>
public static class SampleDecoder
{
    public static float[] ToFloat(ReadOnlySpan<byte> data, int bitsPerSample, bool isFloat)
    {
        switch (bitsPerSample)
        {
            case 32 when isFloat:
            {
                var r = new float[data.Length / 4];
                for (var i = 0; i < r.Length; i++) r[i] = BitConverter.ToSingle(data.Slice(i * 4, 4));
                return r;
            }
            case 16:
            {
                var r = new float[data.Length / 2];
                for (var i = 0; i < r.Length; i++) r[i] = BitConverter.ToInt16(data.Slice(i * 2, 2)) / 32768f;
                return r;
            }
            case 24:
            {
                var r = new float[data.Length / 3];
                for (var i = 0; i < r.Length; i++)
                {
                    var v = data[i * 3] | (data[i * 3 + 1] << 8) | ((sbyte)data[i * 3 + 2] << 16);
                    r[i] = v / 8388608f;
                }
                return r;
            }
            case 32:
            {
                var r = new float[data.Length / 4];
                for (var i = 0; i < r.Length; i++) r[i] = BitConverter.ToInt32(data.Slice(i * 4, 4)) / 2147483648f;
                return r;
            }
            default:
                throw new NotSupportedException($"{bitsPerSample} bit の音声形式には対応していません");
        }
    }

    /// <summary>音量（dBFS）。機器テストのメーター用。</summary>
    public static double LevelDb(ReadOnlySpan<short> pcm)
    {
        if (pcm.IsEmpty) return -120;
        double sum = 0;
        foreach (var s in pcm) sum += (double)s * s;
        var rms = Math.Sqrt(sum / pcm.Length) / 32768.0;
        return 20 * Math.Log10(Math.Max(rms, 1e-6));
    }
}

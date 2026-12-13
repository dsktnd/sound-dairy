using LocalTranscript.Core.Audio;

namespace LocalTranscript.Core.Tests;

public class AudioTests
{
    private static float[] Sine(int rate, int channels, double seconds, double freq, double amp = 0.5)
    {
        var n = (int)(rate * seconds);
        var r = new float[n * channels];
        for (var i = 0; i < n; i++)
        for (var c = 0; c < channels; c++)
            r[i * channels + c] = (float)(amp * Math.Sin(2 * Math.PI * freq * i / rate));
        return r;
    }

    private static int ZeroCrossings(short[] x) => x.Zip(x.Skip(1)).Count(p => p.First < 0 && p.Second >= 0);

    [Theory]
    [InlineData(48000, 2)]
    [InlineData(44100, 1)]
    [InlineData(16000, 1)]
    public void Resamples_to_16k_mono_and_keeps_pitch(int rate, int channels)
    {
        var out16 = new Pcm16Resampler(rate, channels).Process(Sine(rate, channels, 1.0, 440));
        Assert.InRange(out16.Length, 15990, 16010);
        Assert.InRange(ZeroCrossings(out16), 438, 442);
        Assert.InRange(out16.Max(), 15000, 16500); // 振幅 0.5 を保つ
    }

    [Fact]
    public void Block_boundaries_do_not_change_the_output()
    {
        var input = Sine(48000, 2, 1.0, 300);
        var whole = new Pcm16Resampler(48000, 2).Process(input);
        var r = new Pcm16Resampler(48000, 2);
        var parts = new List<short>();
        // WASAPI は 10 ms 前後の半端な長さで届く
        for (var i = 0; i < input.Length; i += 2 * 441)
            parts.AddRange(r.Process(input.AsSpan(i, Math.Min(2 * 441, input.Length - i))));
        Assert.Equal(whole.Length, parts.Count);
        Assert.True(whole.Zip(parts).All(p => Math.Abs(p.First - p.Second) <= 1));
    }

    [Fact]
    public void Decodes_wasapi_sample_formats()
    {
        var f = SampleDecoder.ToFloat(BitConverter.GetBytes(0.25f), 32, true);
        Assert.Equal(0.25f, f[0]);
        var s16 = SampleDecoder.ToFloat(BitConverter.GetBytes((short)-16384), 16, false);
        Assert.Equal(-0.5f, s16[0]);
        var s24 = SampleDecoder.ToFloat(new byte[] { 0x00, 0x00, 0xC0 }, 24, false); // -0.5
        Assert.Equal(-0.5, s24[0], 4);
        var s32 = SampleDecoder.ToFloat(BitConverter.GetBytes(int.MaxValue / 2), 32, false);
        Assert.Equal(0.5, s32[0], 4);
    }

    [Fact]
    public void Level_in_dbfs()
    {
        Assert.Equal(-120, SampleDecoder.LevelDb(ReadOnlySpan<short>.Empty));
        Assert.InRange(SampleDecoder.LevelDb(Enumerable.Repeat((short)16384, 100).ToArray()), -6.1, -5.9);
    }
}

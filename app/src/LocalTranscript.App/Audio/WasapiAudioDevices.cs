using LocalTranscript.Core.Services;
using NAudio.CoreAudioApi;

namespace LocalTranscript.App.Audio;

/// <summary>WASAPI の機器一覧。列挙するだけで入力は開かない。</summary>
public sealed class WasapiAudioDevices : IAudioDevices
{
    public IReadOnlyList<AudioDevice> Microphones() => List(DataFlow.Capture);

    public IReadOnlyList<AudioDevice> Speakers() => List(DataFlow.Render);

    private static IReadOnlyList<AudioDevice> List(DataFlow flow)
    {
        using var e = new MMDeviceEnumerator();
        string? defaultId = null;
        try
        {
            defaultId = e.GetDefaultAudioEndpoint(flow, Role.Communications).ID;
        }
        catch (Exception)
        {
            // 既定の機器がない
        }
        return e.EnumerateAudioEndPoints(flow, DeviceState.Active)
            .Select(d => new AudioDevice(d.ID, d.FriendlyName, d.ID == defaultId))
            .ToList();
    }

    public IAudioSource Open(string source, string? deviceId)
    {
        using var e = new MMDeviceEnumerator();
        var flow = source == "mic" ? DataFlow.Capture : DataFlow.Render;
        var device = deviceId is null ? e.GetDefaultAudioEndpoint(flow, Role.Communications) : e.GetDevice(deviceId);
        return new WasapiAudioSource(source, device);
    }
}

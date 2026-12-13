namespace LocalTranscript.Core.Services;

/// <summary>
/// ポータブル版（インストールなし）の判定。LocalTranscript.exe と同じフォルダーに portable.txt があれば、
/// 記録・履歴・設定・取得したモデルをすべてそのフォルダーの data\ に置く（%LOCALAPPDATA% に書かない）。
/// </summary>
public sealed record PortableMode(bool IsPortable, string? Home, string? Warning)
{
    public const string MarkerFile = "portable.txt";
    public const string DataFolder = "data";

    public static PortableMode Resolve(string appDirectory)
    {
        if (!File.Exists(Path.Combine(appDirectory, MarkerFile)))
            return new PortableMode(false, null, null);
        var home = Path.Combine(appDirectory, DataFolder);
        try
        {
            Directory.CreateDirectory(home);
            var probe = Path.Combine(home, $".write-test-{Guid.NewGuid():N}");
            File.WriteAllText(probe, "");
            File.Delete(probe);
            return new PortableMode(true, home, null);
        }
        catch (Exception e) when (e is UnauthorizedAccessException or IOException)
        {
            // Program Files や読み取り専用のメディアに展開した場合
            return new PortableMode(false, null,
                $"展開したフォルダーに書き込めないため、データは %LOCALAPPDATA%\\LocalTranscript に保存します（{appDirectory}）。" +
                "書き込めるフォルダー（デスクトップや USB メモリなど）に展開し直すと、ポータブル版として動作します。");
        }
    }

    public string Describe() => IsPortable ? $"ポータブル版：データは {Home} に保存します" : "";
}

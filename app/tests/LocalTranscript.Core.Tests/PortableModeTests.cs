using LocalTranscript.Core.Services;

namespace LocalTranscript.Core.Tests;

public class PortableModeTests
{
    [Fact]
    public void Without_marker_uses_default_location()
    {
        var dir = Directory.CreateTempSubdirectory("lt-app").FullName;
        var m = PortableMode.Resolve(dir);
        Assert.False(m.IsPortable);
        Assert.Null(m.Home);
        Assert.False(Directory.Exists(Path.Combine(dir, "data")));
    }

    [Fact]
    public void With_marker_keeps_data_next_to_the_exe()
    {
        var dir = Directory.CreateTempSubdirectory("lt-app").FullName;
        File.WriteAllText(Path.Combine(dir, PortableMode.MarkerFile), "");
        var m = PortableMode.Resolve(dir);
        Assert.True(m.IsPortable);
        Assert.Equal(Path.Combine(dir, "data"), m.Home);
        Assert.True(Directory.Exists(m.Home));
        Assert.Empty(Directory.GetFiles(m.Home!)); // 書き込み確認のファイルは残さない
        Assert.Contains("ポータブル版", m.Describe());
    }

    [Fact]
    public void Read_only_folder_falls_back_with_warning()
    {
        if (OperatingSystem.IsWindows() || Environment.UserName == "root") return; // 権限で再現できない環境
        var dir = Directory.CreateTempSubdirectory("lt-app").FullName;
        File.WriteAllText(Path.Combine(dir, PortableMode.MarkerFile), "");
        File.SetUnixFileMode(dir, UnixFileMode.UserRead | UnixFileMode.UserExecute);
        try
        {
            var m = PortableMode.Resolve(dir);
            Assert.False(m.IsPortable);
            Assert.Contains("書き込めない", m.Warning);
        }
        finally
        {
            File.SetUnixFileMode(dir, UnixFileMode.UserRead | UnixFileMode.UserWrite | UnixFileMode.UserExecute);
        }
    }
}

"""依存ライブラリ (PyAV) の組み合わせで音声デコードが動くことを確認する。"""

import shutil
import subprocess

import pytest

from faster_whisper.audio import decode_audio


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が必要")
def test_decode_mp3(tmp_path):
    mp3 = tmp_path / "tone.mp3"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         str(mp3)],
        check=True,
    )
    audio = decode_audio(str(mp3))
    assert 15000 < len(audio) < 17500  # 16kHz × 約1秒

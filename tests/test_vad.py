import os
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from sound_dairy.settings import SAMPLE_RATE, VadSettings
from sound_dairy.vad import FRAME, FRAME_SEC, Segmenter, SileroVad


class SeqVad:
    """フレームごとの確率を順に返す。"""

    def __init__(self, probs):
        self.probs = list(probs)
        self.i = 0

    def __call__(self, frame):
        p = self.probs[self.i] if self.i < len(self.probs) else 0.0
        self.i += 1
        return p


def run(probs, **cfg):
    chunks = []
    seg = Segmenter("mic", SeqVad(probs), VadSettings(**cfg), chunks.append)
    seg.feed(np.zeros(len(probs) * FRAME, dtype=np.float32), 0.0)
    return seg, chunks


def finals(chunks):
    return [c for c in chunks if c.kind == "final"]


def test_start_needs_three_consecutive_frames():
    _, chunks = run([0.0] * 20 + [0.9, 0.9, 0.1] * 10 + [0.0] * 40)
    assert chunks == []
    _, chunks = run([0.0] * 20 + [0.9] * 3 + [0.0] * 40)
    assert len(finals(chunks)) == 1


def test_end_after_25_quiet_frames_and_hysteresis():
    probs = [0.0] * 10 + [0.9] * 10 + [0.0] * 24 + [0.9] * 10 + [0.0] * 30
    _, chunks = run(probs)
    assert len(finals(chunks)) == 1  # 24 フレームの切れ目では終わらない
    # 0.35～0.60 の間は声が続いているとみなす
    probs = [0.0] * 10 + [0.9] * 10 + [0.5] * 60 + [0.0] * 30
    _, chunks = run(probs)
    f = finals(chunks)
    assert len(f) == 1 and f[0].t_end == pytest.approx((10 + 10 + 60) * FRAME_SEC)


def test_preroll_includes_audio_before_trigger():
    _, chunks = run([0.0] * 50 + [0.9] * 20 + [0.0] * 30)
    c = finals(chunks)[0]
    assert c.t_start == pytest.approx(50 * FRAME_SEC)
    n_pre = round(0.5 / FRAME_SEC)
    # 直前約 0.5 秒（トリガー 3 フレームを含む）＋発話＋語尾の約 0.2 秒
    assert len(c.audio) >= (n_pre - 3 + 20) * FRAME


def test_interim_every_3_seconds_and_split_at_20_seconds():
    n_speech = round(25 / FRAME_SEC)
    _, chunks = run([0.0] * 10 + [0.9] * n_speech + [0.0] * 30)
    interims = [c for c in chunks if c.kind == "interim"]
    f = finals(chunks)
    assert len(f) == 2
    a, b = f
    assert a.reason == "max" and a.duration == pytest.approx(20.0, abs=FRAME_SEC)
    assert b.prev_key == a.key and b.overlap == pytest.approx(1.0, abs=FRAME_SEC)
    assert b.t_start == pytest.approx(a.t_end)  # 区間判定は重複なし
    first = [c for c in interims if c.key == a.key]
    assert len(first) == 6  # 3,6,...,18 秒
    assert all(c.revision < a.revision for c in first)


def test_flush_finalizes_and_clears_preroll():
    seg, chunks = run([0.0] * 10 + [0.9] * 30)
    assert seg.in_speech
    seg.flush("pause")
    assert len(finals(chunks)) == 1 and not seg.in_speech


def test_gap_in_input_is_treated_as_silence():
    chunks = []
    seg = Segmenter("pc", lambda f: 0.9 if f.max() > 0 else 0.0, VadSettings(), chunks.append)
    seg.feed(np.ones(SAMPLE_RATE, dtype=np.float32) * 0.5, 0.0)
    seg.feed(np.ones(SAMPLE_RATE, dtype=np.float32) * 0.5, 10.0)  # 9 秒間音声が届かなかった
    seg.flush()
    f = finals(chunks)
    assert len(f) == 2 and f[1].t_start == pytest.approx(10.0, abs=0.1)


def test_silero_digital_silence_never_triggers():
    """T02: デジタル無音 10 分では認識に何も回さない。"""
    chunks = []
    seg = Segmenter("mic", SileroVad(), VadSettings(), chunks.append)
    for _ in range(600):
        seg.feed(np.zeros(SAMPLE_RATE, dtype=np.float32))
    assert chunks == []


def test_silero_detects_synthetic_speech_after_silence(tmp_path):
    text = "Hello, this is a test of the meeting notes."
    if os.getenv("SOUND_DAIRY_TEST_SPEECH"):
        wav = Path(os.environ["SOUND_DAIRY_TEST_SPEECH"])
    elif shutil.which("espeak-ng"):
        wav = tmp_path / "s.wav"
        subprocess.run(["espeak-ng", "-w", str(wav), text], check=True)
    elif sys.platform == "darwin" and shutil.which("say"):
        wav = tmp_path / "s.aiff"
        subprocess.run(["say", "-v", "Samantha", "-o", str(wav), text], check=True)
    else:
        pytest.skip("espeak-ng または macOS の say が必要")
    from faster_whisper.audio import decode_audio

    speech = decode_audio(str(wav))
    chunks = []
    seg = Segmenter("mic", SileroVad(), VadSettings(), chunks.append)
    seg.feed(np.zeros(SAMPLE_RATE * 30, dtype=np.float32), 0.0)
    seg.feed(speech)
    seg.feed(np.zeros(SAMPLE_RATE * 2, dtype=np.float32))
    f = finals(chunks)
    assert len(f) >= 1
    assert f[0].t_start == pytest.approx(30.0, abs=0.6)  # 冒頭を取りこぼさない

import json

from sound_dairy.cli import collect_inputs, parse_formats
from sound_dairy.writers import Segment, to_json, to_srt, to_txt, to_vtt

SEGS = [Segment(0.0, 1.5, " こんにちは。"), Segment(3661.25, 3662.0, " さようなら。")]
META = {"source": "a.wav", "language": "ja"}


def test_txt():
    assert to_txt(SEGS, META) == "こんにちは。\nさようなら。\n"


def test_srt():
    out = to_srt(SEGS, META)
    assert "1\n00:00:00,000 --> 00:00:01,500\nこんにちは。\n" in out
    assert "2\n01:01:01,250 --> 01:01:02,000\nさようなら。\n" in out


def test_vtt():
    out = to_vtt(SEGS, META)
    assert out.startswith("WEBVTT\n\n")
    assert "01:01:01.250 --> 01:01:02.000\nさようなら。" in out


def test_json():
    data = json.loads(to_json(SEGS, META))
    assert data["text"] == "こんにちは。 さようなら。"
    assert data["language"] == "ja"
    assert len(data["segments"]) == 2


def test_parse_formats():
    assert parse_formats("txt,SRT") == ["txt", "srt"]
    assert set(parse_formats("all")) == {"txt", "srt", "vtt", "json"}


def test_collect_inputs(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.mp3").write_bytes(b"")
    (tmp_path / "sub" / "b.WAV").write_bytes(b"")
    (tmp_path / "note.txt").write_text("x")
    names = [p.name for p in collect_inputs([str(tmp_path)])]
    assert names == ["a.mp3", "b.WAV"]

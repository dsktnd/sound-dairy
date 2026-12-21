"""録音日時の取得と、カレンダー・日時の修正。"""

import os
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from conftest import silence, tone, write_wav
from sound_dairy.recdate import from_filename, from_metadata, parse_meta_time, recording_time

NOW = datetime(2026, 12, 21, 12, 0, 0)


@pytest.mark.parametrize("name,expected", [
    ("TX02_MIC016_20261221_080125_orig.wav", datetime(2026, 12, 21, 8, 1, 25)),
    ("20241215_143000.m4a", datetime(2024, 12, 15, 14, 30, 0)),
    ("2024-12-15 14.30.05.mp3", datetime(2024, 12, 15, 14, 30, 5)),
    ("会議_2024-12-15_1430.wav", datetime(2024, 12, 15, 14, 30, 0)),
    ("REC20241215143000.wav", datetime(2024, 12, 15, 14, 30, 0)),
    ("241215_1430.mp3", datetime(2024, 12, 15, 14, 30, 0)),
])
def test_dates_in_file_names(name, expected):
    assert from_filename(name, NOW) == expected


def test_upload_prefix_is_ignored(tmp_path):
    assert from_filename("1a2b3c4d_241215_1430.m4a", NOW, upload=True) == datetime(2024, 12, 15, 14, 30)
    assert from_filename("1a2b3c4d_meeting.m4a", NOW, upload=True) is None
    up = tmp_path / "uploads"
    up.mkdir()
    p = write_wav(up / "deadbeef_241215_1430.wav", tone(1))
    assert recording_time(p, 1.0, meta={}, now=NOW).start == datetime(2024, 12, 15, 14, 30)


@pytest.mark.parametrize("name", ["録音 (3).m4a", "meeting.wav", "20241315_143000.wav", "20301215_143000.wav",
                                  "track_123456_7890.mp3"])
def test_names_without_a_usable_date(name):
    assert from_filename(name, NOW) is None


def test_metadata_times():
    local = datetime(2024, 12, 15, 5, 30).replace(tzinfo=__import__("datetime").timezone.utc).astimezone().replace(tzinfo=None)
    assert parse_meta_time("2024-12-15T05:30:00.000000Z") == local
    assert parse_meta_time("2024-12-15T14:30:00+0900") == datetime(2024, 12, 15, 5, 30).replace(
        tzinfo=__import__("datetime").timezone.utc).astimezone().replace(tzinfo=None)
    assert parse_meta_time("2024-12-15 14:30:00") == datetime(2024, 12, 15, 14, 30)  # BWF（この PC の時刻）
    assert parse_meta_time("2024") is None and parse_meta_time("2024-12-15") is None
    assert from_metadata({"creation_time": "1970-01-01T00:00:00Z"}, NOW) is None  # 未設定の値
    assert from_metadata({"date": "2024", "creation_time": "2024-12-15 14:30:00"}, NOW) == datetime(2024, 12, 15, 14, 30)


def test_priority_name_then_metadata_then_mtime(tmp_path):
    # 録音機の名前（開始時刻）を、ファイル内の記録（BWF など）より優先する
    p = write_wav(tmp_path / "TX02_MIC016_20261221_080125_orig.wav", np.concatenate([tone(2), silence(1)]))
    end = datetime(2024, 12, 20, 9, 0, 3).timestamp()
    os.utime(p, (end, end))
    rt = recording_time(p, 3.0, meta={"creation_time": "2026-12-21 17:01:28"}, now=NOW)
    assert (rt.start, rt.source) == (datetime(2026, 12, 21, 8, 1, 25), "filename")
    q = p.rename(tmp_path / "voice.wav")
    rt = recording_time(q, 3.0, meta={"creation_time": "2024-12-01 08:00:00"}, now=NOW)
    assert (rt.start, rt.source) == (datetime(2024, 12, 1, 8, 0), "metadata")
    rt = recording_time(q, 3.0, meta={}, now=NOW)
    assert (rt.start, rt.source, rt.estimated) == (datetime(2024, 12, 20, 9, 0), "mtime", True)


def test_m4a_creation_time_is_read(tmp_path):
    av = pytest.importorskip("av")
    path = tmp_path / "voice.m4a"
    with av.open(str(path), "w", format="mp4") as c:
        c.metadata["creation_time"] = "2024-12-15T05:30:00.000000Z"
        st = c.add_stream("aac", rate=16000, layout="mono")
        for i in range(20):
            frame = av.AudioFrame.from_ndarray(np.zeros((1, 1024), dtype=np.float32), format="fltp", layout="mono")
            frame.sample_rate = 16000
            frame.pts = i * 1024
            for pkt in st.encode(frame):
                c.mux(pkt)
        for pkt in st.encode(None):
            c.mux(pkt)
    rt = recording_time(path, 1.3, now=NOW)
    assert rt.source == "metadata"
    assert rt.start == parse_meta_time("2024-12-15T05:30:00Z")


def _file(tmp_path, name, end):
    p = write_wav(tmp_path / name, np.concatenate([silence(1), tone(2), silence(2)]))
    ts = end.timestamp()
    os.utime(p, (ts, ts))
    return p


def test_calendar_and_fixing_the_time(make_engine, tmp_path):
    e = make_engine()
    a = e.add_file(str(_file(tmp_path, "a.wav", datetime(2024, 12, 15, 10, 0, 5))), wait=True)
    b = e.add_file(str(_file(tmp_path, "20241130_235959.wav", datetime(2024, 12, 20, 0, 0))), wait=True)
    # 11/30 23:59:59 から 5 秒の録音は月をまたぐので両方の月に出る
    dec = e.calendar(2024, 12)
    assert [x["id"] for x in dec] == [b["record_id"], a["record_id"]]
    nov = e.calendar(2024, 11)
    assert [x["id"] for x in nov] == [b["record_id"]] and nov[0]["recorded"]["source"] == "filename"
    # 手で直す: 発話の時刻・ファイル・カレンダーが変わる
    d = e.set_recorded_at(a["record_id"], "2024-12-01T09:00")
    assert d["recorded"]["source"] == "manual" and d["recorded"]["start"] == "2024-12-01T09:00:00"
    assert d["utterances"][0]["time"] == "09:00:00"
    full = (Path(d["folder"]) / "full.txt").read_text(encoding="utf-8")
    assert "09:00:00" in full or "09:00" in full
    assert "2024-12-01T09:00:00" in [x["recorded"]["start"] for x in e.calendar(2024, 12)]
    # 空にすると不明（処理した日時で表示）。発話は再生位置に戻る
    d = e.set_recorded_at(a["record_id"], None)
    assert d["recorded"]["source"] == "processed" and d["utterances"][0]["time"] == "00:00:00"
    with pytest.raises(ValueError):
        e.set_recorded_at(a["record_id"], "あした")


def test_live_record_cannot_be_redated(make_engine):
    from conftest import manual_clock  # noqa: F401

    e = make_engine()
    rec = e.store.create_record(name="ライブ", kind="live", folder=e.root / "x", interval_sec=60, settings={})
    e.store.update_record(rec.id, anchors=[[0.0, "2024-12-15T10:00:00"]], position=600.0)
    item = e.history_item(e.store.record(rec.id))
    assert item["recorded"] == {"start": "2024-12-15T10:00:00", "end": "2024-12-15T10:10:00", "source": "live",
                                "label": "ライブで記録", "estimated": False}
    with pytest.raises(ValueError, match="ライブ"):
        e.set_recorded_at(rec.id, "2024-12-01T09:00")


def test_week_range(make_engine, tmp_path):
    e = make_engine()
    a = e.add_file(str(_file(tmp_path, "20241214_235958.wav", datetime(2024, 12, 20))), wait=True)  # 土→日をまたぐ
    b = e.add_file(str(_file(tmp_path, "20241218_100000.wav", datetime(2024, 12, 20))), wait=True)
    ids = lambda xs: [x["id"] for x in xs]  # noqa: E731
    assert ids(e.calendar_range("2024-12-15", "2024-12-22")) == [a["record_id"], b["record_id"]]
    assert ids(e.calendar_range("2024-12-08", "2024-12-15")) == [a["record_id"]]
    assert ids(e.calendar_range("2024-12-22", "2024-12-29")) == []
    with pytest.raises(ValueError):
        e.calendar_range("2024-12-22", "2024-12-01")


def test_redetect_from_file_name(make_engine, tmp_path):
    e = make_engine()
    p = _file(tmp_path, "TX02_MIC016_20241221_080125_orig.wav", datetime(2024, 12, 25, 10, 0))
    r = e.add_file(str(p), wait=True)
    e.set_recorded_at(r["record_id"], "2024-12-01T09:00")  # 違う日時にしてから
    d = e.recorded_from_name(r["record_id"])
    assert d["recorded"]["start"] == "2024-12-21T08:01:25" and d["recorded"]["source"] == "filename"
    assert d["recorded"]["estimated"] is False and d["utterances"][0]["time"] == "08:01:25"
    q = _file(tmp_path, "meeting.wav", datetime(2024, 12, 25, 10, 0))
    r2 = e.add_file(str(q), wait=True)
    with pytest.raises(ValueError, match="ファイル名"):
        e.recorded_from_name(r2["record_id"])


def test_bulk_redetect_from_file_names(make_engine, tmp_path):
    e = make_engine()
    end = datetime(2024, 12, 25, 10, 0)
    a = e.add_file(str(_file(tmp_path, "TX02_MIC016_20241221_080125_orig.wav", end)), wait=True)["record_id"]
    b = e.add_file(str(_file(tmp_path, "TX01_MIC003_20241222_140000_orig.wav", end)), wait=True)["record_id"]
    c = e.add_file(str(_file(tmp_path, "meeting.wav", end)), wait=True)["record_id"]  # ファイル名に日時なし
    m = e.add_file(str(_file(tmp_path, "TX01_MIC004_20241223_090000_orig.wav", end)), wait=True)["record_id"]
    assert e.recorded_from_names_preview() == []  # いまの版で処理したものは、すでにファイル名の日時
    # 以前の版で処理した状態にする: a は日時なし、b は WAV の中の日時、m は手入力
    e.set_recorded_at(a, None)
    e.set_recorded_at(b, "2024-12-22T23:00:00")
    rb = e.store.record(b)
    e.store.update_record(b, settings_json=__import__("json").dumps(
        {**rb.settings, "recorded": {**rb.settings["recorded"], "source": "metadata", "label": "ファイル内の記録"}}))
    e.set_recorded_at(m, "2024-12-01T12:00:00")
    prev = e.recorded_from_names_preview()
    assert [(x["id"], x["new"]) for x in prev] == [(a, "2024-12-21T08:01:25"), (b, "2024-12-22T14:00:00")]
    assert prev[0]["current"]["source"] == "processed" and prev[1]["current"]["start"] == "2024-12-22T23:00:00"
    res = e.recorded_from_names_apply([a, b, c, m])  # 対象外（c・m）は無視する
    assert sorted(res["updated"]) == sorted([a, b]) and res["failed"] == []
    assert e.record_detail(a)["recorded"]["start"] == "2024-12-21T08:01:25"
    assert e.record_detail(b)["utterances"][0]["time"] == "14:00:00"
    assert e.record_detail(m)["recorded"]["start"] == "2024-12-01T12:00:00"  # 手入力はそのまま
    assert e.recorded_from_names_preview() == []


def test_bulk_preview_hides_upload_prefix(make_engine, tmp_path):
    e = make_engine()
    rec = e.store.create_record(name="x", kind="file", folder=e.root / "x", interval_sec=60, settings={},
                                status="completed", source_path=str(tmp_path / "uploads" / "1a2b3c4d_TX02_MIC016_20241221_080125_orig.wav"))
    prev = e.recorded_from_names_preview()
    assert [(x["id"], x["file"], x["new"]) for x in prev] == [(rec.id, "TX02_MIC016_20241221_080125_orig.wav", "2024-12-21T08:01:25")]

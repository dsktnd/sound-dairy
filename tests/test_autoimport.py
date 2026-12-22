"""外部デバイスからの自動取り込み・二重起動の防止・自動起動。"""

import shutil
import sys
from pathlib import Path

import numpy as np
import pytest

from conftest import silence, tone, write_wav
from sound_dairy import autoimport
from sound_dairy.autoimport import AutoImporter, Drive, list_drives, scan, speaker_options
from sound_dairy.settings import Settings
from sound_dairy.startup import SingleInstance, autostart_enabled, set_autostart

A = "TX02_MIC016_20241221_080125_orig.wav"
B = "TX01_MIC003_20241220_200000_orig.wav"


@pytest.fixture
def usb(tmp_path):
    root = tmp_path / "usb"
    (root / "DCIM" / "A").mkdir(parents=True)
    wav = write_wav(tmp_path / "x.wav", np.concatenate([silence(0.5), tone(2), silence(1.5)]))
    shutil.copy(wav, root / A)
    shutil.copy(wav, root / "DCIM" / "A" / B)
    shutil.copy(wav, root / "TX02_MIC016_20241221_080125.wav")  # _orig なしは対象外
    (root / "System Volume Information").mkdir()
    shutil.copy(wav, root / "System Volume Information" / "TX9_MIC9_20241220_100000_orig.wav")
    return root


def make(engine, root, plugged=True):
    state = {"drives": [Drive(str(root), "AAAA0001", "MIC")] if plugged else []}
    events = []
    return AutoImporter(engine, events.append, lambda: list(state["drives"])), state, events


def snapshot(root):
    return {p: (p.stat().st_size, p.stat().st_mtime) for p in Path(root).rglob("*")}


def files(e):
    return [r for r in e.store.records() if r.kind == "file"]


def test_scan_only_named_recordings_in_order(usb):
    assert [f.path.name for f in scan(usb, "TX*_MIC*_orig.wav")] == [B, A]
    assert len(scan(usb, "tx*_orig.WAV; tx02_mic016_20241221_080125.wav")) == 3


def test_ask_once_then_import_only_new(make_engine, usb, tmp_path):
    e = make_engine()
    before = snapshot(usb)
    imp, state, events = make(e, usb)
    imp.check()
    assert events[-1]["status"] == "ask" and events[-1]["count"] == 2 and not files(e)
    imp.check()
    assert len(events) == 1  # 返事を待つあいだ、聞き直さない
    imp.answer("AAAA0001", "allow")
    imp.check()
    e.wait_file()
    assert events[-1] == {"type": "import", "status": "done", "device": "AAAA0001", "label": "MIC", "count": 2, "bad": 0}
    assert sorted(r.status for r in files(e)) == ["completed"] * 2
    copied = tmp_path / "Records" / "2024-12-21" / "録音" / A
    assert copied.read_bytes() == (usb / A).read_bytes()
    assert {r.source_path for r in files(e)} >= {str(copied.resolve())}
    assert snapshot(usb) == before  # デバイスの中は変えない
    n = len(events)
    imp.check()
    assert len(events) == n  # つないだままなら、もう見に行かない
    # 抜き差しして、新しい録音だけを取り込む。記録を消したものも、取り込み直さない
    e.delete(files(e)[0].id)
    state["drives"] = []
    imp.check()
    shutil.copy(usb / A, usb / "TX02_MIC017_20241222_090000_orig.wav")
    state["drives"] = [Drive(str(usb), "AAAA0001", "MIC")]
    imp.check()
    e.wait_file()
    assert events[-1]["count"] == 1 and len(files(e)) == 2
    imp.rescan()
    imp.check()
    assert events[-1]["status"] == "none" and events[-1]["skipped"] == 3


def test_answers_and_off(make_engine, usb):
    e = make_engine()
    imp, state, events = make(e, usb)
    for choice in ("later", "deny"):
        imp.rescan()
        imp.check()
        assert events[-1]["status"] == "ask"
        imp.answer("AAAA0001", choice)
        n = len(events)
        imp.check()
        assert len(events) == n
    imp.rescan()
    imp.check()
    assert not imp.state()["pending"]  # 拒否したデバイスは聞かない
    imp.forget("AAAA0001")
    imp.check()
    imp.answer("AAAA0001", "new_only")
    imp.check()
    assert events[-1]["status"] == "none" and not files(e)
    with pytest.raises(ValueError):
        imp.answer("AAAA0001", "allow")
    e.store.forget_import_device("AAAA0001")
    e.update_settings({"auto_import": False})
    n = len(events)
    imp.check()
    assert len(events) == n


def test_already_transcribed_and_internal_drives_are_skipped(make_engine, usb, tmp_path):
    e = make_engine()
    up = tmp_path / "uploads"  # 画面から読み込んで処理済みのもの
    up.mkdir()
    shutil.copy(usb / A, up / f"0123abcd_{A}")
    e.add_file(str(up / f"0123abcd_{A}"), wait=True)
    imp, state, events = make(e, usb)
    imp.check()
    assert events[-1]["count"] == 1
    # 起動時からある固定ドライブ（内蔵）は見ない。後からつないだものは見る
    fixed = Drive(str(usb), "FFFF0001", "HDD", removable=False)
    imp, state, events = make(e, usb, plugged=False)
    state["drives"] = [fixed]
    imp.check()
    assert not events
    imp, state, events = make(e, usb, plugged=False)
    imp.check()
    state["drives"] = [fixed]
    imp.check()
    assert events[-1]["status"] == "ask"


def test_unplugged_while_copying_continues_next_time(make_engine, usb, tmp_path, monkeypatch):
    e = make_engine()
    e.store.set_import_device("AAAA0001", "MIC", True)
    imp, state, events = make(e, usb)
    real = autoimport.copy_file

    def unplugged(src, folder, stop, progress):
        if src.path.name == A:
            def gone(n):
                raise OSError("デバイスの準備ができていません")
            return real(src, folder, stop, gone)
        return real(src, folder, stop, progress)

    monkeypatch.setattr(autoimport, "copy_file", unplugged)
    imp.check()
    assert events[-1]["status"] == "failed" and "つなぎ直す" in events[-1]["message"] and not imp.active
    monkeypatch.undo()
    e.wait_file()
    assert len(files(e)) == 1 and not list((tmp_path / "Records").rglob("*.part"))
    imp.check()
    e.wait_file()
    assert events[-1]["status"] == "done" and events[-1]["count"] == 1 and len(files(e)) == 2


def test_broken_file_no_space_and_stop(make_engine, usb, monkeypatch):
    e = make_engine()
    e.store.set_import_device("AAAA0001", "MIC", True)
    (usb / A).write_bytes(b"broken" * 100)
    imp, state, events = make(e, usb)
    monkeypatch.setattr(autoimport, "KEEP_FREE", 1 << 60)
    imp.check()
    assert "空き容量" in events[-1]["message"] and not files(e)
    monkeypatch.undo()
    imp._stop.set()  # コピー中にアプリを閉じた → 何も失敗扱いにしない
    n = len(events)
    imp.check()
    assert len(events) == n and not e.store.imported_keys()
    imp._stop.clear()
    imp.rescan()
    imp.check()
    e.wait_file()
    assert events[-1]["count"] == 1 and events[-1]["bad"] == 1
    imp.rescan()
    imp.check()
    assert events[-1]["status"] == "none"  # 壊れた録音を、つなぐたびに試さない


def test_settings_and_speakers():
    assert speaker_options("off") == {"diarize": False}
    assert speaker_options("3") == {"diarize": True, "speakers": 3}
    assert speaker_options("max4") == {"diarize": True, "max_speakers": 4}
    s = Settings()
    s.validate()
    for key, bad in (("import_pattern", ""), ("import_pattern", "*"), ("import_pattern", "*.*"), ("import_speakers", "many")):
        t = Settings()
        with pytest.raises(ValueError):
            t.set_value(key, bad)


def test_single_instance(tmp_path):
    a, b = SingleInstance(tmp_path), SingleInstance(tmp_path)
    assert a.acquire()
    a.publish("http://127.0.0.1:1/#token=x")
    assert not b.acquire() and b.running_url() == "http://127.0.0.1:1/#token=x"
    a.release()
    assert b.acquire() and b.running_url() is None
    b.release()


def test_second_start_opens_running_screen(tmp_path, monkeypatch):
    from sound_dairy import web

    monkeypatch.setenv("SOUND_DAIRY_HOME", str(tmp_path))
    first = SingleInstance(tmp_path)
    assert first.acquire()
    first.publish("http://127.0.0.1:1/#token=x")
    opened = []
    monkeypatch.setattr(web, "_open_running", lambda url, profile, window: opened.append(url))
    try:
        assert web.run(lambda emit: pytest.fail("二重に起動した"), log=lambda m: None) == 0
    finally:
        first.release()
    assert opened == ["http://127.0.0.1:1/#token=x"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows のみ")
def test_windows_drives_and_autostart(tmp_path):
    drives = list_drives()
    system = Path(sys.executable).drive or "C:"
    assert any(d.root.startswith("C:") and not d.removable and d.id for d in drives), (system, drives)
    bat = tmp_path / "Local Transcript.bat"
    name = "LocalTranscriptTest"
    assert autostart_enabled(bat, name) is False
    set_autostart(True, bat, name)
    try:
        assert autostart_enabled(bat, name) is True
    finally:
        set_autostart(False, bat, name)
    assert autostart_enabled(bat, name) is False
    set_autostart(False, bat, name)  # 既になくても失敗しない


@pytest.mark.skipif(sys.platform == "win32", reason="Windows 以外")
def test_not_available_elsewhere():
    assert list_drives() == [] and autostart_enabled() is None
    with pytest.raises(RuntimeError):
        set_autostart(True)

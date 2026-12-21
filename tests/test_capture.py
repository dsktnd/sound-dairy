"""音声取得: 機器の読み取りと処理を分けること、止まった機器の開き直し、診断ログ。"""

import threading
import time
import warnings

import numpy as np

import sound_dairy.capture as capture
from sound_dairy.diag import Diag, install_warning_hook


class FakeRecorder:
    def __init__(self, dev):
        self.dev = dev

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def record(self, numframes):
        time.sleep(0.005)
        self.dev.reads += 1
        if self.dev.fail_after and self.dev.reads > self.dev.fail_after:
            raise OSError("機器が外れました")
        return np.full((numframes, 1), 0.1, dtype=np.float32)


class FakeDevice:
    name = "偽のマイク"

    def __init__(self, fail_after=0):
        self.reads, self.fail_after = 0, fail_after

    def recorder(self, **kw):
        return FakeRecorder(self)


def test_reader_keeps_reading_while_processing_is_slow(monkeypatch):
    dev = FakeDevice()
    monkeypatch.setattr(capture, "open_device", lambda s, n: dev)
    got, release = [], threading.Event()

    def on_audio(source, samples, arrived):
        got.append((len(samples), arrived))
        release.wait(5)  # 処理が詰まる

    c = capture.CaptureThread("mic", None, on_audio, lambda s, m: None)
    c.start()
    time.sleep(0.3)
    reads = dev.reads
    assert reads >= 20 and len(got) == 1  # 処理が止まっていても機器からは読み続ける
    assert c.backlog >= reads - 3
    release.set()
    time.sleep(0.2)
    c.stop()
    arrivals = [a for _, a in got]
    assert len(got) > 20 and arrivals == sorted(arrivals)  # 受け取った時刻が順に付く


def test_reader_error_is_reported(monkeypatch):
    dev = FakeDevice(fail_after=3)
    monkeypatch.setattr(capture, "open_device", lambda s, n: dev)
    errors = []
    c = capture.CaptureThread("mic", None, lambda *a: None, lambda s, m: errors.append((s, m)))
    c.start()
    time.sleep(0.2)
    c.stop()
    assert errors == [("mic", "機器が外れました")]


def test_diag_log_rotation_and_warnings(tmp_path, monkeypatch):
    d = Diag()
    for i in range(12):
        (tmp_path / f"web-2026010{i:02d}-000000.log").write_text("x")
    path = d.configure(tmp_path)
    assert len(list(tmp_path.glob("web-*.log"))) == 10 and path.exists()
    d.write("テスト")
    assert "テスト" in path.read_text(encoding="utf-8")
    import sound_dairy.diag as diag_mod

    monkeypatch.setattr(diag_mod, "diag", d)
    old = warnings.showwarning
    try:
        install_warning_hook()
        for _ in range(3):
            warnings.warn("data discontinuity in recording", RuntimeWarning)
        warnings.warn("ほかの警告", UserWarning)
    finally:
        warnings.showwarning = old
    assert d.take("discontinuity") == 3
    assert "ほかの警告" in path.read_text(encoding="utf-8")


def test_cli_forwards_capture_arrival(monkeypatch, make_engine):
    from types import SimpleNamespace
    from sound_dairy import cli
    from conftest import tone

    e = make_engine()
    answers = iter(["", "q"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    monkeypatch.setattr(cli, "_engine", lambda args: e)

    class Mic:
        name = "test"

        def __init__(self, src, device, on_audio, on_error):
            self.on_audio = on_audio

        def start(self):
            self.on_audio("mic", tone(1), time.monotonic())

        def stop(self):
            pass

    monkeypatch.setattr(capture, "CaptureThread", Mic)
    assert cli.cmd_live(SimpleNamespace(mode="mic", name="test", mic_device=None)) == 0
    assert any(ev["type"] == "final" for ev in e.events)


def test_stop_preserves_queued_audio(monkeypatch):
    dev = FakeDevice()
    monkeypatch.setattr(capture, "open_device", lambda s, n: dev)
    release = threading.Event()
    got = []

    def accept(src, data, arrived):
        got.append(arrived)
        release.wait(3)

    c = capture.CaptureThread("mic", None, accept, lambda *a: None)
    c.start()
    end = time.monotonic() + 3
    while c.backlog < 4 and time.monotonic() < end:
        time.sleep(0.01)
    closer = threading.Thread(target=c.stop)
    closer.start()
    try:
        assert c._stop.wait(2)
    finally:
        release.set()
        closer.join(5)
    assert len(got) == c.stats["blocks"] >= 4

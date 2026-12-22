"""ブラウザ版（sound-dairy web）: 接続の制限、ライブ・ファイルの操作、受け取りファイルの後始末。"""

import http.client
import json
import queue
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from conftest import FakeAsr, FakeLLM, FakeTranslator, amp_vad, silence, tone, write_wav
from sound_dairy.engine import Engine
from sound_dairy.settings import Settings
from sound_dairy.web import WebApp, WebServer


class FakeCapture:
    opened = []
    fail = None

    def __init__(self, source, device, on_audio, on_error):
        if FakeCapture.fail:
            raise OSError(FakeCapture.fail)
        self.source, self.on_audio, self.name = source, on_audio, f"偽の{source}"
        self.stopped = False
        FakeCapture.opened.append(self)

    def start(self):
        if self.source == "mic":
            self.on_audio("mic", np.concatenate([silence(0.5), tone(2), silence(1.5)]))

    def stop(self):
        self.stopped = True


@pytest.fixture
def web(tmp_path):
    FakeCapture.opened, FakeCapture.fail = [], None
    s = Settings(interval_min=1, records_dir=str(tmp_path / "Records"))

    def factory(emit):
        return Engine(s, emit=emit, root=tmp_path / "home", asr_factory=FakeAsr,
                      translator_factory=FakeTranslator, llm_factory=FakeLLM, vad_factory=lambda: amp_vad)

    app = WebApp(factory, capture_factory=FakeCapture)
    server = WebServer(app, port=0)
    server.start()
    events: "queue.Queue[dict]" = queue.Queue()
    app.hub.hooks.append(events.put)
    yield app, server, events
    server.stop()
    app.close()


def request(server, method, path, body=None, token=True, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    h = {"Host": f"127.0.0.1:{server.port}"}
    if token:
        h["X-Token"] = server.token
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, (json.loads(data) if r.getheader("Content-Type", "").startswith("application/json") else data), r


def cmd(server, _cmd, **args):
    status, j, _ = request(server, "POST", "/api/cmd", {"cmd": _cmd, **args})
    assert status == 200
    return j


def wait_for(events, pred, timeout=10):
    while True:
        ev = events.get(timeout=timeout)
        if pred(ev):
            return ev


def test_only_this_pc_with_token_can_operate(web):
    app, server, _ = web
    status, j, _ = request(server, "POST", "/api/cmd", {"cmd": "status"}, token=False)
    assert status == 401 and not j["ok"]
    status, _, _ = request(server, "POST", "/api/cmd", {"cmd": "status"}, headers={"X-Token": "x" * 32})
    assert status == 401
    status, _, _ = request(server, "POST", "/api/cmd", {"cmd": "status"}, headers={"Host": "evil.example"})
    assert status == 403  # DNS リバインディング
    status, _, _ = request(server, "POST", "/api/cmd", {"cmd": "status"}, headers={"Origin": "http://evil.example"})
    assert status == 403  # ほかのサイトのページから
    status, _, _ = request(server, "GET", "/api/events", token=False)
    assert status == 401
    assert not cmd(server, "shutdown")["ok"]  # 画面からは使わないコマンド
    assert cmd(server, "status")["ok"]


def test_static_page_has_security_headers(web):
    _, server, _ = web
    status, body, r = request(server, "GET", "/", token=False)
    assert status == 200 and b"Local Transcript" in body
    assert "script-src 'self'" in r.getheader("Content-Security-Policy")
    assert r.getheader("X-Content-Type-Options") == "nosniff"


def test_live_round_trip_and_pause_releases_inputs(web):
    app, server, events = web
    j = cmd(server, "start_live", mode="both", name="定例")
    assert j["ok"], j
    rid = j["result"]["record_id"]
    ev = wait_for(events, lambda e: e["type"] == "final")
    assert ev["record_id"] == rid and ev["source"] == "mic"
    assert {c.source for c in FakeCapture.opened} == {"mic", "pc"}
    assert cmd(server, "pause")["ok"]
    assert all(c.stopped for c in FakeCapture.opened)  # 一時停止中は入力を解放する
    assert cmd(server, "resume")["ok"]
    assert len(FakeCapture.opened) == 4
    stop = cmd(server, "stop_live")["result"]
    assert stop["utterances"] >= 1 and stop["record_id"] == rid
    assert app.info()["live"] == "stopped"


def test_device_failure_stops_before_recording(web):
    app, server, _ = web
    FakeCapture.fail = "権限がありません"
    j = cmd(server, "start_live", mode="mic")
    assert not j["ok"] and "マイク" in j["error"] and "権限がありません" in j["error"]
    assert app.engine.live.state == "stopped"


def test_upload_is_processed_then_removed(web, tmp_path):
    app, server, events = web
    wav = write_wav(tmp_path / "会議.wav", np.concatenate([silence(1), tone(2), silence(1)]))
    status, j, _ = request(server, "POST", "/api/upload?name=%E4%BC%9A%E8%AD%B0.wav", wav.read_bytes(),
                           headers={"Content-Type": "application/octet-stream"})
    assert status == 200 and j["ok"]
    up = Path(j["result"]["path"])
    assert up.exists() and up.parent == app.uploads and up.name.endswith("_会議.wav")
    assert cmd(server, "add_file", path=str(up), name="会議", direction="off-ja")["ok"]
    done = wait_for(events, lambda e: e["type"] == "record_finished")
    assert done["utterances"] == 1
    assert not up.exists()  # 処理後は受け取ったコピーを消す（本文・履歴は残る）
    assert app.engine.store.utterances(done["record_id"])


def test_broken_upload_is_rejected_and_removed(web):
    app, server, _ = web
    status, j, _ = request(server, "POST", "/api/upload?name=../../evil.wav", b"not audio",
                           headers={"Content-Type": "application/octet-stream"})
    up = Path(j["result"]["path"])
    assert up.parent == app.uploads  # 名前に含まれるフォルダーは無視する
    j = cmd(server, "add_file", path=str(up))
    assert not j["ok"]
    assert not up.exists()
    j = cmd(server, "add_file", path=str(Path(__file__)))
    assert not j["ok"] and "受け取ったファイル" in j["error"]


def test_settings_from_screen(web):
    _, server, _ = web
    j = cmd(server, "settings_set", values={"glossary": ["藤田"], "replacements": ["ふじた => 藤田"],
                                            "hallucination_filter": True, "mic_device": None})
    assert j["ok"] and j["result"]["glossary"] == ["藤田"]
    j = cmd(server, "settings_set", values={"replacements": ["矢印なし"]})
    assert not j["ok"] and "置換リスト" in j["error"]


def test_events_stream(web):
    app, server, _ = web
    c = http.client.HTTPConnection("127.0.0.1", server.port, timeout=10)
    c.request("GET", f"/api/events?token={server.token}", headers={"Host": f"127.0.0.1:{server.port}"})
    r = c.getresponse()
    assert r.status == 200 and r.getheader("Content-Type").startswith("text/event-stream")
    threading.Timer(0.3, lambda: app.hub.emit({"type": "status", "message": "こんにちは"})).start()
    while True:
        line = r.fp.readline().decode("utf-8").strip()
        if line.startswith("data:"):
            assert json.loads(line[5:]) == {"type": "status", "message": "こんにちは"}
            break
    c.close()


def test_stalled_input_is_reopened(web, monkeypatch):
    app, server, events = web
    monkeypatch.setattr(WebApp, "STALL_SEC", 0.3)
    status, r, _ = request(server, "POST", "/api/cmd", {"cmd": "start_live", "mode": "mic"})
    assert status == 200 and r["ok"]
    first = FakeCapture.opened[-1]
    first.last_audio = 0.0  # 音声が届かなくなった
    deadline = time.monotonic() + 5
    while len(FakeCapture.opened) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    assert len(FakeCapture.opened) == 2 and first.stopped
    assert app.captures["mic"] is FakeCapture.opened[-1]
    request(server, "POST", "/api/cmd", {"cmd": "stop_live"})


def test_multiple_uploads_are_queued_and_cleaned(web, tmp_path):
    app, server, events = web
    assert cmd(server, "start_live", mode="mic")["ok"]  # ライブ中は待機列に入る
    ups, jobs = [], []
    for i in range(3):
        wav = write_wav(tmp_path / f"f{i}.wav", np.concatenate([silence(1), tone(2), silence(1)]))
        status, j, _ = request(server, "POST", f"/api/upload?name=f{i}.wav", wav.read_bytes(),
                               headers={"Content-Type": "application/octet-stream"})
        up = Path(j["result"]["path"])
        ups.append(up)
        r = cmd(server, "add_file", path=str(up), name=f"会議{i}", direction="off-ja")
        assert r["ok"] and r["result"]["queued"] and r["result"]["position"] == i + 1
        jobs.append(r["result"]["job_id"])
    q = cmd(server, "file_queue")["result"]
    assert [x["job_id"] for x in q] == jobs and all(x["status"] == "waiting" for x in q)
    assert cmd(server, "remove_queued", job_id=jobs[1])["ok"]
    assert not ups[1].exists()  # 取り消したファイルの受け取りコピーは消す
    assert cmd(server, "stop_live")["ok"]
    store = app.engine.store
    names = []
    while len(names) < 2:
        ev = wait_for(events, lambda e: e["type"] == "record_finished")
        rec = store.record(ev["record_id"])
        if rec.kind == "file":
            names.append(rec.name)
    assert names == ["会議0", "会議2"]  # 追加した順に処理する
    deadline = time.monotonic() + 5
    while (ups[0].exists() or ups[2].exists()) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not ups[0].exists() and not ups[2].exists()
    assert cmd(server, "file_queue")["result"] == []


def test_records_folder_from_screen(web, tmp_path, monkeypatch):
    app, server, _ = web
    new = tmp_path / "議事録"
    j = cmd(server, "settings_set", values={"records_dir": str(new)})
    assert j["ok"] and j["result"]["records_path"] == str(new)
    monkeypatch.setattr(app, "demo", True)  # 実際にはフォルダーを開かない
    j = cmd(server, "open_folder", which="records")
    assert j["ok"] and j["result"] == str(new)
    j = cmd(server, "pick_folder")
    assert not j["ok"] and "直接入力" in j["error"]
    (tmp_path / "x.txt").write_text("")
    j = cmd(server, "settings_set", values={"records_dir": str(tmp_path / "x.txt" / "y")})
    assert not j["ok"] and "書き込めません" in j["error"]


def test_reconnect_and_resume_after_total_input_loss(web):
    app, server, events = web
    rid = cmd(server, "start_live", mode="mic", name="復旧試験", directions={"mic": "ja-en"})["result"]["record_id"]
    old = app.captures["mic"]
    assert cmd(server, "set_direction", source="mic", direction="en-ja")["ok"]
    assert cmd(server, "mute", source="mic", on=True)["ok"]
    info = cmd(server, "app_info")["result"]
    assert info["live_record"] == rid
    opts = info["live_options"]
    assert opts["directions"] == {"mic": "en-ja"}
    assert opts["name"] == "復旧試験" and opts["mode"] == "mic" and opts["muted"] == {"mic": True}
    assert cmd(server, "mute", source="mic", on=False)["ok"]
    app._on_capture_error("mic", "lost")
    assert app.info()["live"] == "paused"
    assert cmd(server, "resume")["ok"]
    assert old.stopped and not app.engine.live.lost["mic"]
    assert cmd(server, "stop_live")["result"]["utterances"] == 2
    assert app.info()["live_options"] is None


def test_stop_during_device_open_releases_capture(web):
    from concurrent.futures import ThreadPoolExecutor

    app, _, _ = web
    opening, release = threading.Event(), threading.Event()

    def slow_open(*args):
        opening.set()
        assert release.wait(5)
        return FakeCapture(*args)

    app.capture_factory = slow_open
    with ThreadPoolExecutor(max_workers=2) as pool:
        start = pool.submit(app.command, "start_live", {"mode": "mic"})
        assert opening.wait(5)
        stop = pool.submit(app.command, "stop_live", {})
        try:
            assert not stop.done()
        finally:
            release.set()
        assert start.result()["record_id"] == stop.result()["record_id"]
    assert not app.captures and FakeCapture.opened[0].stopped


def test_upload_keeps_file_time_for_recording_date(web, tmp_path):
    from datetime import datetime

    app, server, events = web
    wav = write_wav(tmp_path / "a.wav", np.concatenate([silence(1), tone(2), silence(1)]))
    end_ms = int(datetime(2024, 12, 15, 14, 30, 4).timestamp() * 1000)
    status, j, _ = request(server, "POST", f"/api/upload?name=voice.wav&mtime={end_ms}", wav.read_bytes(),
                           headers={"Content-Type": "application/octet-stream"})
    assert status == 200 and j["ok"]
    assert cmd(server, "add_file", path=j["result"]["path"], name="会議", direction="off-ja")["ok"]
    done = wait_for(events, lambda e: e["type"] == "record_finished")
    rec = cmd(server, "record", record_id=done["record_id"])["result"]
    assert rec["recorded"]["start"] == "2024-12-15T14:30:00" and rec["recorded"]["source"] == "mtime"
    cal = cmd(server, "calendar", year=2024, month=12)["result"]
    assert [x["id"] for x in cal] == [done["record_id"]]
    rec = cmd(server, "set_recorded_at", record_id=done["record_id"], start="2024-12-14T09:00:00")["result"]
    assert rec["recorded"]["source"] == "manual"


def test_uploads_survive_restart_for_resume(tmp_path):
    """閉じたときに待機中・中断だった受け取りファイルは残し、次に起動したら続きを処理する。"""
    s = Settings(interval_min=1, records_dir=str(tmp_path / "Records"))
    home = tmp_path / "home"

    def factory(emit):
        return Engine(s, emit=emit, root=home, asr_factory=FakeAsr,
                      translator_factory=FakeTranslator, llm_factory=FakeLLM, vad_factory=lambda: amp_vad)

    app = WebApp(factory, capture_factory=FakeCapture)
    app.uploads.mkdir(parents=True, exist_ok=True)
    stray = app.uploads / "deadbeef_stray.wav"
    stray.write_bytes(b"x")
    audio = np.concatenate([silence(1), tone(2), silence(1)])
    kept = write_wav(app.uploads / "0123abcd_待機.wav", audio)
    app.engine.start_live("mic", ticker=False)
    job = app.engine.add_file(str(kept), name="待機")
    assert job["queued"]
    app.engine.live.stop()
    app.engine._closing = True  # ライブ終了で処理が始まる前に閉じたことにする
    app.close()
    assert kept.exists()

    app2 = WebApp(factory, capture_factory=FakeCapture)
    try:
        assert not stray.exists()  # どこからも使われていない受け取りファイルは消す
        assert app2.resumed_files == 1
        assert app2.command("app_info", {})["resumed_files"] == 1
        app2.engine.wait_file()
        rec = [r for r in app2.engine.store.records() if r.kind == "file"][0]
        assert rec.status == "completed" and rec.name == "待機"
        assert not kept.exists()  # 最後まで処理したら消す
    finally:
        app2.close()


def test_regroup_speakers_from_screen(web, tmp_path):
    from sound_dairy.diarize import SpeakerTurn

    class Fake:
        def process(self, audio, num_speakers=0, threshold=0.5, progress=None, max_speakers=0):
            return [SpeakerTurn(0.0, 10.0, 1)]

    app, server, events = web
    app.engine._diarizer_factory = Fake
    wav = write_wav(tmp_path / "a.wav", np.concatenate([silence(1), tone(2), silence(1)]))

    def up():
        return request(server, "POST", "/api/upload?name=a.wav", wav.read_bytes(),
                       headers={"Content-Type": "application/octet-stream"})[1]["result"]["path"]

    assert cmd(server, "add_file", path=up(), name="a", direction="off-ja", diarize=False)["ok"]
    rid = wait_for(events, lambda e: e["type"] == "record_finished")["record_id"]
    app.engine.wait_file()
    d = cmd(server, "record", record_id=rid)["result"]
    assert d["speakers"] == [] and d["source_exists"] is False
    assert not cmd(server, "regroup_speakers", record_id=rid)["ok"]  # 元のファイルがない
    assert not cmd(server, "regroup_speakers", record_id=rid, path=str(wav))["ok"]  # 受け取ったもの以外は不可
    path = up()
    assert cmd(server, "regroup_speakers", record_id=rid, path=path, max_speakers=3)["ok"]
    assert wait_for(events, lambda e: e["type"] == "regroup" and e["status"] != "processing")["status"] == "done"
    app.engine._regroup_thread.join(5)
    assert cmd(server, "record", record_id=rid)["result"]["speakers"] == [1]
    assert wav.exists() and not Path(path).exists()  # 受け取ったコピーだけを消す

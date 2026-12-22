"""中断したファイルを続きから処理する・アプリを閉じても待機列を次回へ引き継ぐ。"""

import json
from pathlib import Path

import pytest

from sound_dairy.pipeline import RecordPipeline
from test_file_and_history import meeting_wav


def cancel_at(monkeypatch, engine, t_cancel):
    """処理位置が t_cancel 秒を過ぎたら、処理中のファイルを止める（キャンセル・アプリを閉じた場合を再現）。"""
    orig = RecordPipeline.close_until
    fired = []

    def close_until(self, t, open_start):
        orig(self, t, open_start)
        if t >= t_cancel and not fired and engine.file_job is not None:
            fired.append(t)
            engine.file_job.cancel()

    monkeypatch.setattr(RecordPipeline, "close_until", close_until)
    return lambda: monkeypatch.setattr(RecordPipeline, "close_until", orig)


def test_resume_interrupted_file_appends_to_same_record(make_engine, tmp_path, monkeypatch):
    e = make_engine(interval_min=1)
    wav = meeting_wav(tmp_path)
    restore = cancel_at(monkeypatch, e, 70)
    r = e.add_file(str(wav), wait=True)
    restore()
    rid = r["record_id"]
    assert r["status"] == "interrupted"
    assert len(e.store.utterances(rid)) == 2
    info = e.record_detail(rid)["resume"]
    assert info["possible"] and info["from"] == pytest.approx(61.5, abs=0.2)  # 最後に確定した発話の終わり

    r2 = e.resume_file(rid, wait=True)
    assert r2["record_id"] == rid and r2["status"] == "completed"
    utts = e.store.utterances(rid)
    assert [u["section"] for u in utts] == [1, 1, 3, 4]  # 途中から足した分も同じ記録に、重複なし
    assert [s["idx"] for s in e.store.sections(rid)] == [1, 2, 3, 4]
    assert e.store.sections(rid)[3]["t_end"] == pytest.approx(210.0, abs=0.1)
    assert e.store.record(rid).status == "completed"
    full = (Path(r2["folder"]) / "full.txt").read_text(encoding="utf-8")
    assert full.count("音声") >= 4
    assert e.record_detail(rid)["resume"] == {"possible": False}
    started = [ev for ev in e.events if ev["type"] == "file_started"]
    assert started[-1]["resumed_from"] == pytest.approx(61.5, abs=0.2)
    with pytest.raises(ValueError):
        e.resume_file(rid)


def test_resume_needs_source_file(make_engine, tmp_path, monkeypatch):
    e = make_engine(interval_min=1)
    wav = meeting_wav(tmp_path)
    restore = cancel_at(monkeypatch, e, 70)
    rid = e.add_file(str(wav), wait=True)["record_id"]
    restore()
    wav.unlink()
    info = e.record_detail(rid)["resume"]
    assert info["possible"] is False and "見つかりません" in info["reason"]
    with pytest.raises(ValueError):
        e.resume_file(rid)


def test_closing_app_keeps_queue_for_next_start(make_engine, tmp_path, monkeypatch):
    import threading

    home = tmp_path / "home"
    e = make_engine(interval_min=1, root=home)
    e.start_live("mic", ticker=False)  # ライブ中に並べておき、終了後に 1 つ目を処理させる
    paths = []
    for i in range(3):
        d = tmp_path / f"q{i}"
        d.mkdir()
        paths.append(meeting_wav(d))
    jobs = [e.add_file(str(p), name=f"会議{i}") for i, p in enumerate(paths)]
    saved = json.loads((home / "file_queue.json").read_text(encoding="utf-8"))
    assert [it["name"] for it in saved["items"]] == ["会議0", "会議1", "会議2"]

    # 1 つ目の処理中（70 秒の位置）にアプリを閉じる
    closer = []
    orig = RecordPipeline.close_until

    def close_until(self, t, open_start):
        orig(self, t, open_start)
        if t >= 70 and not closer:
            closer.append(threading.Thread(target=e.close))
            closer[0].start()

    monkeypatch.setattr(RecordPipeline, "close_until", close_until)
    e.stop_live()
    while not closer:
        e._file_thread.join(0.05)
    closer[0].join(30)
    monkeypatch.undo()
    saved = json.loads((home / "file_queue.json").read_text(encoding="utf-8"))["items"]
    assert [it["name"] for it in saved] == ["会議0", "会議1", "会議2"]
    first = saved[0]["resume_record"]

    # 次に起動したら、途中のものは続きから、待機中のものは最初から処理する
    e2 = make_engine(interval_min=1, root=home)
    assert first and e2.store.record(first).status == "interrupted"
    assert len([r for r in e2.store.records() if r.kind == "file"]) == 1  # 待機中の 2 つはまだ処理していない
    assert e2.resume_pending() == 3
    e2.wait_file()
    recs = [r for r in e2.store.records() if r.kind == "file"]
    assert len(recs) == 3 and all(r.status == "completed" for r in recs)
    assert [u["section"] for u in e2.store.utterances(first)] == [1, 1, 3, 4]
    assert not (home / "file_queue.json").exists()
    queued = [ev for ev in e2.events if ev["type"] == "file_queued"]
    assert [ev["job_id"] for ev in queued] == [j["job_id"] for j in jobs]
    assert queued[0]["resume"] is True and queued[1]["resume"] is False


def test_crash_while_processing_resumes_next_time(make_engine, tmp_path, monkeypatch):
    """異常終了（close を呼ばない）でも、処理中だったファイルは次回に続きから処理する。"""
    home = tmp_path / "home"
    e = make_engine(interval_min=1, root=home, start_summaries=False)
    wav = meeting_wav(tmp_path)
    snapshot = []
    orig = RecordPipeline.close_until

    def close_until(self, t, open_start):
        orig(self, t, open_start)
        if t >= 70 and not snapshot:  # この時点で落ちたことにする
            snapshot.append((home / "file_queue.json").read_text(encoding="utf-8"))
            e.file_job.cancel()

    monkeypatch.setattr(RecordPipeline, "close_until", close_until)
    rid = e.add_file(str(wav), wait=True)["record_id"]
    monkeypatch.undo()
    # 異常終了した状態に戻す（処理中の記録と、処理中に保存した待機列）
    (home / "file_queue.json").write_text(snapshot[0], encoding="utf-8")
    e.store.update_record(rid, status="processing")
    assert json.loads(snapshot[0])["items"][0]["record_id"] == rid
    e.close = lambda: None

    e2 = make_engine(interval_min=1, root=home)
    assert rid in e2.recovered
    assert e2.resume_pending() == 1
    e2.wait_file()
    assert e2.store.record(rid).status == "completed"
    assert [u["section"] for u in e2.store.utterances(rid)] == [1, 1, 3, 4]


def test_broken_saved_queue_is_ignored(make_engine, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "file_queue.json").write_text("{broken", encoding="utf-8")
    e = make_engine(root=home)
    assert e.resume_pending() == 0
    (home / "file_queue.json").write_text(json.dumps({"version": 1, "items": [
        {"id": "x1", "path": str(tmp_path / "missing.wav"), "name": "なし", "direction": "auto"}]}), encoding="utf-8")
    assert e.resume_pending() == 0
    assert any(ev["type"] == "file_failed" and "前回の続き" in ev["message"] for ev in e.events)

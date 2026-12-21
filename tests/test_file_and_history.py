"""ファイル変換（UI-02, T01, T06, T07）、要約の再実行・復旧（T09）、処理プロセスの接続。"""

import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from conftest import EN_AMP, silence, tone, write_wav
from sound_dairy.audio_io import UnsupportedAudio, probe
from sound_dairy.engine import Engine, serve
from sound_dairy.settings import Settings


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def meeting_wav(tmp_path) -> Path:
    # 0:10 発話 / 0:59.5～1:01.5 境界をまたぐ発話 / 2:00 ちょうど開始 / 3:20 英語 / 3:30 終了
    audio = np.concatenate([
        silence(10), tone(2), silence(47.5), tone(2), silence(58.5),
        tone(2), silence(78), tone(2, EN_AMP), silence(8),
    ])
    path = write_wav(tmp_path / "meeting.wav", audio)
    end = datetime(2024, 12, 15, 14, 33, 30).timestamp()  # 更新日時 = 録音の終わり → 14:30:00 開始
    os.utime(path, (end, end))
    return path


def test_file_sections_and_outputs(make_engine, tmp_path):
    e = make_engine(interval_min=1)
    wav = meeting_wav(tmp_path)
    before = sha(wav)
    r = e.add_file(str(wav), wait=True)
    assert r["status"] == "completed" and r["sections"] == 4
    rid = r["record_id"]
    utts = e.store.utterances(rid)
    assert [u["section"] for u in utts] == [1, 1, 3, 4]  # 境界をまたぐ発話は開始側、2:00 ちょうどは次
    assert utts[2]["t_start"] == pytest.approx(120.0, abs=0.04)
    secs = e.store.sections(rid)
    assert secs[1]["note"] == "発話なし"
    assert secs[3]["t_end"] == pytest.approx(210.0, abs=0.1)  # 端数の区間も対象
    folder = Path(r["folder"])
    names = sorted(p.name for p in folder.iterdir())
    assert "002_transcript.md" not in names and "full.txt" in names
    head = (folder / "003_transcript.md").read_text(encoding="utf-8").splitlines()[0]
    # 録音日時（ここではファイルの更新日時から推定）が分かれば実際の時刻、再生位置も添える
    assert head == "meeting　｜　区間 03　｜　2024-12-15　14:32～14:33（再生位置 00:02:00～00:03:00）"
    assert "[14:32:00] 音声　" in (folder / "003_transcript.md").read_text(encoding="utf-8")
    assert e.record_detail(rid)["recorded"] == {"start": "2024-12-15T14:30:00", "end": "2024-12-15T14:33:30",
                                                "source": "mtime", "label": "ファイルの更新日時から推定",
                                                "estimated": True}
    assert e.summaries.wait_idle(5)
    assert {p.name for p in folder.glob("*_summary.md")} == {"001_summary.md", "003_summary.md", "004_summary.md"}
    assert sha(wav) == before  # 元ファイルは変更しない
    assert any(ev["type"] == "progress" for ev in e.events)


def test_all_silent_file(make_engine, tmp_path):
    e = make_engine()
    wav = write_wav(tmp_path / "quiet.wav", silence(90))
    r = e.add_file(str(wav), wait=True)
    assert r["message"] == "発話が検出されませんでした"
    assert e.fake_asr.calls == []
    assert not list(Path(r["folder"]).glob("*_summary.md"))
    assert not list(Path(r["folder"]).glob("*_transcript.md"))


def test_broken_and_mismatched_files(tmp_path):
    bad = tmp_path / "broken.mp3"
    bad.write_bytes(b"\x00garbage" * 100)
    before = sha(bad)
    with pytest.raises(UnsupportedAudio):
        probe(bad)
    assert sha(bad) == before
    wav = write_wav(tmp_path / "x.wav", tone(1))
    fake = tmp_path / "x.mp3"
    shutil.copy(wav, fake)
    with pytest.raises(UnsupportedAudio, match="中身は"):
        probe(fake)
    with pytest.raises(UnsupportedAudio, match="対応していない形式"):
        probe(tmp_path / "x.ogg")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg が必要")
@pytest.mark.parametrize("ext,args", [(".mp3", []), (".m4a", ["-c:a", "aac"]), (".flac", [])])
def test_supported_formats(tmp_path, ext, args):
    wav = write_wav(tmp_path / "a.wav", tone(2))
    out = tmp_path / f"a{ext}"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(wav), *args, str(out)], check=True)
    assert probe(out).duration == pytest.approx(2.0, abs=0.1)


def test_cancel_keeps_confirmed_part(make_engine, tmp_path):
    e = make_engine(interval_min=1)
    wav = meeting_wav(tmp_path)
    from sound_dairy.audio_io import probe as _probe
    from sound_dairy.filejob import FileJob

    rec = e._new_record("中断", "file", {}, str(wav))
    job = FileJob(e._pipeline(rec, {"file": "auto"}), _probe(wav), e._vad_factory(), e.settings.vad)
    orig = job.pipeline.close_until

    def close_and_cancel(t, open_start):
        orig(t, open_start)
        if t >= 70:
            job.cancel()

    job.pipeline.close_until = close_and_cancel
    r = job.run()
    assert r["status"] == "interrupted"
    assert len(e.store.utterances(rec.id)) == 2
    assert e.store.record(rec.id).status == "interrupted"


def test_file_waits_while_live_runs(make_engine, tmp_path):
    e = make_engine()
    e.start_live("mic", ticker=False)
    assert e.add_file(str(meeting_wav(tmp_path)))["queued"] is True
    assert any(ev["type"] == "file_queued" for ev in e.events)
    e.stop_live()
    e.wait_file()
    files = [r for r in e.store.records() if r.kind == "file"]
    assert len(files) == 1 and files[0].status == "completed"


def test_summary_failure_and_rerun(make_engine, tmp_path):
    e = make_engine(interval_min=1)
    e.fake_llm.fail = True
    r = e.add_file(str(meeting_wav(tmp_path)), wait=True)
    e.summaries.wait_idle(5)
    statuses = [s["summary_status"] for s in e.store.sections(r["record_id"])]
    assert statuses == ["failed", "none", "failed", "failed"]
    assert (Path(r["folder"]) / "001_transcript.md").exists()  # 失敗しても本文は保持
    e.fake_llm.fail = False
    assert e.rerun_summary(r["record_id"]) == 3
    e.summaries.wait_idle(5)
    assert [s["summary_status"] for s in e.store.sections(r["record_id"])] == ["done", "none", "done", "done"]


def test_recovery_after_crash(make_engine, tmp_path):
    home = tmp_path / "home"
    e = make_engine(interval_min=1, root=home, start_summaries=False)
    from conftest import manual_clock

    clock, mono = manual_clock()
    s = e.start_live("mic", ticker=False, clock=clock)
    for i in range(40):
        s.feed("mic", tone(0.1) if 5 <= i < 25 else np.zeros(1600, np.float32), i * 0.1)
        mono.t += 0.1
    s._asr.join(5)
    rid = s.pipeline.record.id
    assert e.store.record(rid).status == "running"
    # 異常終了（stop も close も呼ばない）→ 次回起動
    e2 = make_engine(interval_min=1, root=home)
    assert rid in e2.recovered
    rec = e2.store.record(rid)
    assert rec.status == "incomplete"
    assert (Path(rec.folder) / "001_transcript.md").exists()
    assert e2.summaries.wait_idle(5)  # 未完了の要約だけが自動で再開する
    assert e2.store.sections(rid)[0]["summary_status"] == "done"


def test_retranslate_after_language_fix(make_engine, tmp_path):
    e = make_engine()
    r = e.add_file(str(write_wav(tmp_path / "a.wav", np.concatenate([silence(1), tone(2), silence(2)]))), wait=True)
    u = e.store.utterances(r["record_id"])[0]
    assert u["tr_text"].startswith("<en>")
    e.retranslate(u["id"], language="en", text="Fixed text.")
    u = e.store.utterances(r["record_id"])[0]
    assert u["language"] == "en" and u["tr_text"] == "<ja>Fixed text."
    assert "<ja>Fixed text." in (Path(r["folder"]) / "001_bilingual.md").read_text(encoding="utf-8")


def test_history_search_and_delete(make_engine, tmp_path):
    e = make_engine()
    wav = write_wav(tmp_path / "a.wav", np.concatenate([silence(1), tone(2), silence(2)]))
    r = e.add_file(str(wav), name="設計定例", wait=True)
    e.summaries.wait_idle(5)
    assert [x.id for x in e.store.records("設計")] == [r["record_id"]]
    assert [x.id for x in e.store.records("発話")] == [r["record_id"]]  # 本文で検索
    files = e.delete_preview(r["record_id"])
    assert files and all(Path(r["folder"]) in f.parents for f in files)
    e.delete(r["record_id"])
    assert e.store.records() == [] and wav.exists()


def test_serve_protocol(tmp_path):
    from conftest import FakeAsr, FakeLLM, FakeTranslator, amp_vad

    s = Settings(interval_min=1, records_dir=str(tmp_path / "Records"))
    pcm = (np.concatenate([tone(2), silence(2)]) * 32767).astype("<i2")
    lines = [json.dumps({"id": 1, "cmd": "start_live", "mode": "mic", "name": "会議"})]
    for i in range(0, len(pcm), 1600):
        lines.append(json.dumps({"cmd": "audio", "source": "mic", "t": i / 16000,
                                 "pcm16": base64.b64encode(pcm[i:i + 1600].tobytes()).decode()}))
    lines += [json.dumps({"id": 2, "cmd": "stop_live"}), json.dumps({"id": 3, "cmd": "history"}),
              json.dumps({"id": 4, "cmd": "nope"}), json.dumps({"id": 5, "cmd": "shutdown"})]
    out = io.StringIO()
    serve(lambda emit: Engine(s, emit=emit, root=tmp_path / "home", asr_factory=FakeAsr,
                              translator_factory=FakeTranslator, llm_factory=FakeLLM,
                              vad_factory=lambda: amp_vad),
          stdin=io.StringIO("\n".join(lines) + "\n"), stdout=out)
    evs = [json.loads(x) for x in out.getvalue().splitlines()]
    assert evs[0]["type"] == "ready"
    ok = {e["id"]: e for e in evs if e["type"] == "ok"}
    assert ok[2]["result"]["utterances"] == 1
    assert ok[3]["result"][0]["name"] == "会議"
    assert any(e["type"] == "final" for e in evs)
    assert any(e["type"] == "error" and e["id"] == 4 for e in evs)


def test_record_detail_and_settings(make_engine, tmp_path):
    e = make_engine()
    wav = write_wav(tmp_path / "a.wav", np.concatenate([silence(1), tone(2), silence(2)]))
    end = datetime(2024, 12, 15, 10, 0, 5).timestamp()
    os.utime(wav, (end, end))
    r = e.add_file(str(wav), wait=True)
    e.summaries.wait_idle(5)
    d = e.record_detail(r["record_id"])
    assert d["sections"][0]["summary"]["要点"] and d["utterances"][0]["translation"]
    assert d["utterances"][0]["time"] == "10:00:00"  # 録音 10:00:00 開始 + 0.992 秒（フレーム単位）
    s = e.update_settings({"interval_min": 30, "vad.start_threshold": 0.5, "mic_direction": "ja-en"})
    assert s["interval_min"] == 30 and s["vad"]["start_threshold"] == 0.5
    with pytest.raises(ValueError):
        e.update_settings({"interval_min": 0})
    assert e.settings.interval_min == 30  # 不正な値は反映しない
    assert json.loads((tmp_path / "home" / "settings.json").read_text())["mic_direction"] == "ja-en"


def test_demo_serve_via_cli(tmp_path):
    """C# から起動するのと同じ方法（別プロセス・UTF-8）でデモエンジンを動かす。"""
    import os
    import sys

    pcm = (np.concatenate([silence(0.5), tone(2), silence(1.5)]) * 32767).astype("<i2")
    lines = [json.dumps({"id": 1, "cmd": "start_live", "mode": "mic", "name": "日本語の記録"}, ensure_ascii=False)]
    lines += [json.dumps({"cmd": "audio", "source": "mic", "t": i / 16000,
                          "pcm16": base64.b64encode(pcm[i:i + 1600].tobytes()).decode()})
              for i in range(0, len(pcm), 1600)]
    lines += [json.dumps({"id": 2, "cmd": "stop_live"}), json.dumps({"id": 3, "cmd": "shutdown"})]
    env = dict(os.environ, SOUND_DAIRY_HOME=str(tmp_path / "h"))
    p = subprocess.run([sys.executable, "-m", "sound_dairy", "serve", "--demo"], input="\n".join(lines) + "\n",
                       capture_output=True, text=True, encoding="utf-8", env=env, timeout=60)
    evs = [json.loads(x) for x in p.stdout.splitlines()]
    finals = [x for x in evs if x["type"] == "final"]
    assert finals and finals[0]["text"].startswith("（デモ）")
    assert any(x["type"] == "ok" and x["id"] == 2 for x in evs)


def test_multiple_files_are_processed_in_order(make_engine, tmp_path):
    """複数のファイルは待機列に入り、1 つずつ順に処理する。待機中のものは取り消せる。"""
    e = make_engine()
    e.start_live("mic", ticker=False)  # ライブ中は待機させて、順番と取り消しを確かめる
    paths = []
    for i in range(4):
        d = tmp_path / f"f{i}"
        d.mkdir()
        paths.append(meeting_wav(d))
    jobs = [e.add_file(str(p), name=f"会議{i}") for i, p in enumerate(paths)]
    assert [j["position"] for j in jobs] == [1, 2, 3, 4] and all(j["queued"] for j in jobs)
    assert [q["name"] for q in e.file_queue()] == ["会議0", "会議1", "会議2", "会議3"]
    assert e.remove_queued(jobs[2]["job_id"]) == str(paths[2])
    with pytest.raises(KeyError):
        e.remove_queued(jobs[2]["job_id"])
    e.stop_live()
    e.wait_file()
    started = [ev["job_id"] for ev in e.events if ev["type"] == "file_started"]
    assert started == [jobs[0]["job_id"], jobs[1]["job_id"], jobs[3]["job_id"]]
    names = [r.name for r in sorted((r for r in e.store.records() if r.kind == "file"), key=lambda r: r.created_at)]
    assert sorted(names) == ["会議0", "会議1", "会議3"]
    assert e.file_queue() == []


def test_cancel_all_files(make_engine, tmp_path):
    e = make_engine()
    e.start_live("mic", ticker=False)
    for i in range(3):
        d = tmp_path / f"c{i}"
        d.mkdir()
        e.add_file(str(meeting_wav(d)))
    removed = e.cancel_file(all=True)
    assert len(removed) == 3 and e.file_queue() == []
    assert sum(ev["type"] == "file_removed" for ev in e.events) == 3
    e.stop_live()
    e.wait_file()
    assert not [r for r in e.store.records() if r.kind == "file"]


def test_failed_file_does_not_stop_the_queue(make_engine, tmp_path):
    e = make_engine()
    e.start_live("mic", ticker=False)
    d1, d2 = tmp_path / "a", tmp_path / "b"
    d1.mkdir()
    d2.mkdir()
    bad, good = meeting_wav(d1), meeting_wav(d2)
    j1 = e.add_file(str(bad))
    e.add_file(str(good))
    real = e._new_record

    def broken(name, kind, extra, source_path=None):
        if source_path and source_path.endswith(str(bad.relative_to(tmp_path))):
            raise OSError("書き込めません")
        return real(name, kind, extra, source_path=source_path)

    e._new_record = broken
    e.stop_live()
    e.wait_file()
    assert any(ev["type"] == "file_failed" and ev["job_id"] == j1["job_id"] for ev in e.events)
    assert len([r for r in e.store.records() if r.kind == "file"]) == 1

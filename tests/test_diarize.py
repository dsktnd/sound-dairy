"""話者分離（ファイル）: 話者の付け方、話者交代での区切り、名前の付け替え、モデルの取得。"""

import sqlite3
from pathlib import Path

import numpy as np
import pytest

from conftest import silence, tone, write_wav
from sound_dairy.diarize import SpeakerTurn, assign, renumber, speaker_changes, speaker_name
from sound_dairy.store import Store


def test_renumber_assign_and_changes():
    turns = renumber([(5.0, 8.0, 7), (0.0, 4.0, 3), (8.2, 9.0, 3)])
    assert [(t.start, t.speaker) for t in turns] == [(0.0, 1), (5.0, 2), (8.2, 1)]  # 登場順に 1, 2
    assert assign(turns, 0.5, 3.0) == 1
    assert assign(turns, 3.5, 7.0) == 2  # 重なりの長いほう
    assert assign(turns, 4.3, 4.6) == 1  # 重なりなし → 近いほう（1 秒以内）
    assert assign(turns, 20.0, 21.0) is None
    assert speaker_changes(turns) == [5.0, 8.2]  # 1 秒以内の交代
    assert speaker_changes(turns, max_gap=0.5) == [8.2]
    assert speaker_changes([SpeakerTurn(0, 4, 1), SpeakerTurn(4.5, 6, 2)]) == [4.5]
    assert speaker_name(2, {"2": "田中"}) == "田中" and speaker_name(1, {}) == "話者1"


class FakeDiarizer:
    calls = []
    fail = None

    def process(self, audio, num_speakers=0, threshold=0.5, progress=None, max_speakers=0):
        FakeDiarizer.calls.append((len(audio), num_speakers, threshold))
        if FakeDiarizer.fail:
            raise RuntimeError(FakeDiarizer.fail)
        for f in (0.5, 1.0):
            if progress and progress(f):
                return []
        # 0.5～2.5 秒は A、2.5～4.5 秒は B（間を置かずに交代）、5.5～7 秒は A
        return renumber([(0.5, 2.5, 9), (2.5, 4.5, 4), (5.5, 7.0, 9)])


@pytest.fixture
def conv(tmp_path):
    audio = np.concatenate([silence(0.5), tone(4.0), silence(1.0), tone(1.5), silence(1.0)])
    return write_wav(tmp_path / "会議.wav", audio)


def test_file_with_speakers(make_engine, conv):
    FakeDiarizer.calls, FakeDiarizer.fail = [], None
    e = make_engine(diarizer_factory=FakeDiarizer)
    r = e.add_file(str(conv), wait=True, speakers=2)
    assert FakeDiarizer.calls[0][1] == 2
    d = e.record_detail(r["record_id"])
    got = [(u["source_label"], round(u["t_start"], 1)) for u in d["utterances"]]
    # 間を置かない交代（2.5 秒）で発話を区切り、それぞれに話者を付ける
    assert [g[0] for g in got] == ["話者1", "話者2", "話者1"], got
    assert d["speakers"] == [1, 2]
    full = (e.store.record(r["record_id"]).folder)
    from pathlib import Path

    assert "話者2" in Path(full, "full.txt").read_text(encoding="utf-8")
    assert any(ev.get("type") == "speakers" and ev["count"] == 2 for ev in e.events)
    assert any(ev.get("type") == "final" and ev.get("source_label") == "話者2" for ev in e.events)

    d = e.rename_speakers(r["record_id"], {"1": " 田中 ", "2": ""})
    assert [u["source_label"] for u in d["utterances"]] == ["田中", "話者2", "田中"]
    assert "田中" in Path(full, "full.txt").read_text(encoding="utf-8")
    assert "田中" in Path(full, "001_transcript.md").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        e.rename_speakers(r["record_id"], {"5": "佐藤"})


def test_file_without_diarization_and_failures(make_engine, conv):
    FakeDiarizer.calls, FakeDiarizer.fail = [], None
    e = make_engine(diarizer_factory=FakeDiarizer)
    r = e.add_file(str(conv), wait=True, diarize=False)
    assert not FakeDiarizer.calls
    assert {u["source_label"] for u in e.record_detail(r["record_id"])["utterances"]} == {"音声"}

    FakeDiarizer.fail = "壊れたモデル"
    r = e.add_file(str(conv), wait=True)  # 失敗しても本文は作る
    assert r["status"] == "completed"
    assert {u["source_label"] for u in e.record_detail(r["record_id"])["utterances"]} == {"音声"}
    assert any("話者を分けられませんでした" in (ev.get("message") or "") for ev in e.events)


def test_missing_models_skip_diarization(make_engine, conv, tmp_path):
    e = make_engine(settings={"models_dir": str(tmp_path / "none")})
    r = e.add_file(str(conv), wait=True)
    assert r["status"] == "completed"
    assert any("話者分離のモデルが未導入" in (ev.get("message") or "") for ev in e.events)


def test_cancel_during_diarization(make_engine, conv):
    e = make_engine()

    class Slow(FakeDiarizer):
        def process(self, audio, num_speakers=0, threshold=0.5, progress=None, max_speakers=0):
            e.cancel_file()
            return [] if progress(0.5) else super().process(audio, num_speakers, threshold, progress)

    e._diarizer_factory = Slow
    r = e.add_file(str(conv), wait=True)
    assert r["status"] == "interrupted"


def test_store_adds_speaker_column_to_old_history(tmp_path):
    db = tmp_path / "old.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE utterances (id TEXT PRIMARY KEY, record_id TEXT NOT NULL, section INTEGER NOT NULL, "
                "source TEXT NOT NULL, t_start REAL NOT NULL, t_end REAL NOT NULL, wall_start TEXT, language TEXT, "
                "lang_uncertain INTEGER NOT NULL DEFAULT 0, direction TEXT NOT NULL, text TEXT NOT NULL, "
                "created_at TEXT NOT NULL)")
    con.commit()
    con.close()
    s = Store(db)
    cols = {r[1] for r in s._db.execute("PRAGMA table_info(utterances)")}
    s.close()
    assert "speaker" in cols


def test_segmenter_cut():
    from sound_dairy.settings import VadSettings
    from sound_dairy.vad import Segmenter
    from conftest import amp_vad

    chunks = []
    seg = Segmenter("file", amp_vad, VadSettings(), chunks.append, interim=False)
    seg.feed(np.concatenate([silence(0.3), tone(1.0)]), 0.0)
    seg.cut("speaker")
    seg.feed(np.concatenate([tone(1.0), silence(1.5)]), seg.now)
    finals = [c for c in chunks if c.kind == "final"]
    assert len(finals) == 2 and finals[0].reason == "speaker"
    assert finals[1].t_start == pytest.approx(1.3, abs=0.15)


def test_download_diar_models(tmp_path, monkeypatch):
    import io
    import tarfile

    import sound_dairy.models as models
    from sound_dairy.settings import Settings

    arc = tmp_path / "seg.tar.bz2"
    with tarfile.open(arc, "w:bz2") as t:
        for name, data in (("sherpa-onnx-pyannote-segmentation-3-0/model.onnx", b"seg"),
                           ("sherpa-onnx-pyannote-segmentation-3-0/LICENSE", b"MIT")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    emb = tmp_path / "emb.onnx"
    emb.write_bytes(b"emb")
    monkeypatch.setattr(models, "DIAR_SEGMENTATION_URL", arc.as_uri())
    monkeypatch.setattr(models, "DIAR_EMBEDDING_URL", emb.as_uri())
    s = Settings(models_dir=str(tmp_path / "models"))
    spec = next(m for m in models.model_specs(s) if m.key == "diar")
    assert not models.is_installed(s, spec)
    dest = models.download(s, spec, log=lambda m: None)
    assert models.is_installed(s, spec)
    assert sorted(p.name for p in dest.iterdir()) == ["LICENSE-segmentation.txt", "README.txt", "embedding.onnx",
                                                        "segmentation.onnx"]
    assert [p.name for p in (tmp_path / "models").iterdir()] == ["speaker-diarization"]


def unit(*v):
    a = np.array(v, dtype=float)
    return a / np.linalg.norm(a)


def test_merge_speakers():
    from sound_dairy.diarize import merge_speakers, solo_parts

    # 1・2 は同じ声、3 は別の声、4 はごく短い（3 に近い）、5 は短すぎて声の特徴なし
    dur = {1: 60.0, 2: 30.0, 3: 50.0, 4: 1.0, 5: 0.2}
    voices = {1: unit(1, 0.1, 0), 2: unit(1, 0.3, 0), 3: unit(0, 1, 0.2), 4: unit(0, 0.5, 1)}
    m = merge_speakers(dur, voices)
    assert m[1] == m[2] == m[5] and m[3] == m[4] and m[1] != m[3]
    # 上限・人数の指定は、声が似ていなくてもその人数までまとめる
    far = {1: unit(1, 0, 0), 2: unit(0, 1, 0), 3: unit(0, 0.5, 1)}
    d3 = {1: 30.0, 2: 30.0, 3: 30.0}
    assert len(set(merge_speakers(d3, far).values())) == 3
    assert len(set(merge_speakers(d3, far, max_speakers=2).values())) == 2
    assert len(set(merge_speakers(d3, far, max_speakers=5).values())) == 3
    assert len(set(merge_speakers(d3, far, exact=2).values())) == 2
    # 人数の指定では、似た声でも指定より少なくしない・ほとんど話さない人も数える
    assert len(set(merge_speakers(dur, voices, exact=4).values())) == 4
    assert merge_speakers({}, {}) == {}
    assert set(merge_speakers({1: 0.2, 2: 0.1}, {}).values()) == {1}
    parts = solo_parts([SpeakerTurn(0, 4, 1), SpeakerTurn(3, 6, 2), SpeakerTurn(5, 5.5, 1)])
    assert parts == {1: [(0, 3)], 2: [(4, 5), (5.5, 6)]}


def last_regroup(e):
    return [ev for ev in e.events if ev["type"] == "regroup"][-1]


class ManySpeakers(FakeDiarizer):
    """自動では発話ごとに別人、人数・上限の指定があれば 2 人。"""
    calls = []

    def process(self, audio, num_speakers=0, threshold=0.5, progress=None, max_speakers=0):
        ManySpeakers.calls.append((num_speakers, max_speakers))
        if progress and progress(0.5):
            return []
        last = 9 if num_speakers or max_speakers else 5
        return renumber([(0.5, 2.5, 9), (2.5, 4.5, 4), (5.5, 7.0, last)])


def test_regroup_speakers_keeps_text_and_names(make_engine, conv, tmp_path):
    from pathlib import Path

    ManySpeakers.calls = []
    e = make_engine(diarizer_factory=ManySpeakers)
    rid = e.add_file(str(conv), wait=True)["record_id"]
    before = e.rename_speakers(rid, {"1": "田中", "2": "佐藤"})
    assert before["speakers"] == [1, 2, 3] and before["source_exists"]
    e.regroup_speakers(rid, max_speakers=2, wait=True)
    assert ManySpeakers.calls == [(0, 0), (0, 2)]
    after = e.record_detail(rid)
    assert [u["source_label"] for u in after["utterances"]] == ["田中", "佐藤", "田中"]
    assert [(u["id"], u["text"]) for u in after["utterances"]] == [(u["id"], u["text"]) for u in before["utterances"]]
    assert "話者3" not in Path(after["folder"], "full.txt").read_text(encoding="utf-8")
    assert last_regroup(e)["count"] == 2

    other = write_wav(tmp_path / "別.wav", tone(3.0))
    with pytest.raises(ValueError, match="長さが違います"):
        e.regroup_speakers(rid, path=str(other))
    with pytest.raises(ValueError):
        e.regroup_speakers(rid, speakers=30)
    conv.unlink()
    with pytest.raises(ValueError, match="見つかりません"):
        e.regroup_speakers(rid)


def test_regroup_cancel_and_failure_keep_speakers(make_engine, conv):
    e = make_engine(diarizer_factory=ManySpeakers)
    rid = e.add_file(str(conv), wait=True)["record_id"]

    class Cancel(ManySpeakers):
        def process(self, *a, **k):
            assert e.busy()
            e.cancel_regroup()
            return super().process(*a, **k)

    class Fail(ManySpeakers):
        def process(self, *a, **k):
            raise RuntimeError("壊れた")

    for factory, status in ((Cancel, "cancelled"), (Fail, "failed")):
        e._diarizer_factory = factory
        e.regroup_speakers(rid, speakers=2, wait=True)
        assert last_regroup(e)["status"] == status
        assert e.record_detail(rid)["speakers"] == [1, 2, 3]
    assert not e.busy()


def test_resume_relabels_first_half(make_engine, conv):
    e = make_engine(diarizer_factory=ManySpeakers)
    rid = e.add_file(str(conv), wait=True, max_speakers=2)["record_id"]
    first, *rest = e.store.utterances(rid)
    with e.store.tx() as db:  # 前半だけ処理して止まった状態。前回は別の番号だった
        for u in rest:
            db.execute("DELETE FROM utterances WHERE id=?", (u["id"],))
    e.store.set_speakers(rid, {first["id"]: 2})
    e.store.update_record(rid, status="interrupted", position=2.5)
    e.resume_file(rid, wait=True)
    assert ManySpeakers.calls[-1] == (0, 2)  # 上限の指定も引き継ぐ
    assert [u["speaker"] for u in e.store.utterances(rid)] == [1, 2, 1]


def test_summaries_wait_while_files_run(make_engine, conv):
    """ファイルの処理中・話者の分け直し中は要約を待たせ、終わったら必ず再開する。"""
    held = []

    class Watch(ManySpeakers):
        def process(self, *a, **k):
            held.append(e.summaries.held)
            return super().process(*a, **k)

    e = make_engine(diarizer_factory=Watch)
    rid = e.add_file(str(conv), wait=True)["record_id"]
    assert held == [True] and not e.summaries.held
    assert e.summaries.wait_idle(5) and e.store.sections(rid)[0]["summary_status"] == "done"
    e.regroup_speakers(rid, speakers=2, wait=True)
    assert held == [True, True] and not e.summaries.held
    # 理由が 2 つあるときは、両方なくなるまで待つ
    e.summaries.hold(True, "認識の遅れ")
    e.summaries.hold(True, key="file")
    e.summaries.hold(False)
    assert e.summaries.held
    e.summaries.hold(False, key="file")
    assert not e.summaries.held


class FakeSpeakerDiarizer:
    """モデルの代わりに、音の大きさを「声」とみなす（まとめる手順の試験用）。"""

    def __new__(cls, cancel_at=None):
        from sound_dairy import diarize as d

        self = object.__new__(type("T", (d.SpeakerDiarizer,), {"__init__": lambda s: None}))
        self.threads, self.timing = 2, {}

        def segment(audio, starts, step):
            out = np.zeros((len(starts), 589, 3), np.uint8)
            for w, a in enumerate(starts):
                step(w / len(starts))
                for f in range(589):
                    v = audio[a + f * d.FRAME: a + f * d.FRAME + 1]
                    if len(v) and v[0] > 0:
                        out[w, f, 0 if v[0] < 0.5 else 1] = 1
            return out

        def embed(audio, jobs, step):
            step(0.0)
            return [unit(1, 0.0, 0.1) if np.mean([audio[a:b].mean() for a, b in p]) < 0.5 else unit(0, 1, 0.1)
                    for p in jobs]

        self._segment, self._embed_all = segment, embed
        return self


def test_process_joins_windows_and_stops():
    import types

    pytest.importorskip("sherpa_onnx")
    import sherpa_onnx

    d = FakeSpeakerDiarizer()
    d._so = types.SimpleNamespace(FastClustering=sherpa_onnx.FastClustering,
                                  FastClusteringConfig=sherpa_onnx.FastClusteringConfig)
    sr = 16000
    # A 0～12 秒、B 12～20 秒、無音、A 23～30 秒（窓の長さ・ずらす幅より長い発話もつながる）
    audio = np.concatenate([np.full(12 * sr, 0.2), np.full(8 * sr, 0.9), np.zeros(3 * sr), np.full(7 * sr, 0.2)])
    marks = []
    turns = d.process(audio, progress=lambda p: marks.append(p))
    assert [t.speaker for t in turns] == [1, 2, 1]
    assert [round(t.start) for t in turns] == [0, 12, 23] and [round(t.end) for t in turns] == [12, 20, 30]
    assert marks == sorted(marks) and 0 <= marks[0] and marks[-1] <= 1
    assert len({t.speaker for t in d.process(audio, max_speakers=1)}) == 1
    assert d.process(np.zeros(30 * sr)) == []
    assert d.process(audio, progress=lambda p: p > 0.2) == []  # 中止
    assert [t.speaker for t in d.process(np.zeros(100))] == [1]


def test_delete_waits_for_summary_being_written(make_engine, conv, monkeypatch):
    """要約の書き込み中に記録を消しても失敗せず（Windows）、ファイルも残らない。"""
    import threading

    from sound_dairy import output

    e = make_engine()
    rid = e.add_file(str(conv), wait=True)["record_id"]
    assert e.summaries.wait_idle(5)
    folder = Path(e.store.record(rid).folder)
    writing, go, order = threading.Event(), threading.Event(), []
    real = output.atomic_write

    def slow(path, text):
        writing.set()
        go.wait(5)
        real(path, text)
        order.append("written")

    monkeypatch.setattr(output, "atomic_write", slow)
    w = threading.Thread(target=e.writer.write_summary, args=(rid, 1))
    w.start()
    assert writing.wait(5)
    d = threading.Thread(target=lambda: (e.delete(rid), order.append("deleted")))
    d.start()
    d.join(0.3)
    assert d.is_alive()  # 書き終わるまで待っている
    go.set()
    w.join(5)
    d.join(5)
    assert order == ["written", "deleted"] and not folder.exists()
    # 削除済みの記録の要約は、何もせずに終わる（要約の処理を止めない）
    n = len(e.events)
    assert e.summaries.run_job(rid, 1) is False and len(e.events) == n

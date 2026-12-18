"""話者分離（ファイル）: 話者の付け方、話者交代での区切り、名前の付け替え、モデルの取得。"""

import sqlite3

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

    def process(self, audio, num_speakers=0, threshold=0.5, progress=None):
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
        def process(self, audio, num_speakers=0, threshold=0.5, progress=None):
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

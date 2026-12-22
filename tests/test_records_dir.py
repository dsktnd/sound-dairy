"""記録の保存先の変更（設定画面）。"""

import os
from pathlib import Path

import numpy as np
import pytest

from conftest import silence, tone, write_wav
from sound_dairy import engine as engine_mod
from sound_dairy.settings import Settings


def _wav(tmp_path):
    return write_wav(tmp_path / "talk.wav", np.concatenate([silence(0.5), tone(2), silence(1.5)]))


def test_new_records_go_to_the_new_folder(make_engine, tmp_path):
    e = make_engine()
    first = e.add_file(str(_wav(tmp_path)), wait=True)
    new = tmp_path / "共有" / "議事録"
    d = e.update_settings({"records_dir": str(new)})
    assert d["records_dir"] == str(new) and d["records_path"] == str(new)
    assert new.is_dir() and not list(new.glob(".write-test-*"))
    second = e.add_file(str(_wav(tmp_path)), wait=True)
    assert Path(second["folder"]).parent.parent == new
    assert Path(first["folder"]).parent.parent == tmp_path / "Records"  # これまでの記録は元の場所
    assert Path(e.record_detail(first["record_id"])["folder"]).is_dir()
    # 保存した設定を読み込み直しても同じ
    assert Settings.load(e.root / "settings.json").records_path() == new


def test_reset_to_default(make_engine, tmp_path, monkeypatch):
    monkeypatch.setenv("SOUND_DAIRY_HOME", str(tmp_path / "data"))
    e = make_engine()
    d = e.update_settings({"records_dir": "  "})
    assert d["records_dir"] == "" and d["records_path"] == str(tmp_path / "data" / "Records")


def test_unwritable_folder_is_refused(make_engine, tmp_path):
    e = make_engine()
    blocker = tmp_path / "file.txt"
    blocker.write_text("x")
    with pytest.raises(ValueError, match="書き込めません"):
        e.update_settings({"records_dir": str(blocker / "sub")})
    assert e.settings.records_dir == str(tmp_path / "Records")  # 変更しない


def test_relative_path_needs_portable(make_engine, monkeypatch):
    monkeypatch.setattr(engine_mod, "bundle_root", lambda: None)
    e = make_engine()
    with pytest.raises(ValueError, match="ドライブから始まる"):
        e.update_settings({"records_dir": "Records2"})


def test_portable_folder_inside_bundle_is_saved_relative(make_engine, tmp_path, monkeypatch):
    bundle = tmp_path / "LocalTranscript"
    data = bundle / "data"
    data.mkdir(parents=True)
    monkeypatch.setenv("SOUND_DAIRY_HOME", str(data))
    monkeypatch.setattr(engine_mod, "bundle_root", lambda: bundle)
    monkeypatch.setattr(engine_mod, "portable_home", lambda: data)
    e = make_engine()
    d = e.update_settings({"records_dir": str(bundle / "議事録")})
    assert d["records_dir"] == os.path.join("..", "議事録")
    assert Path(d["records_path"]).resolve() == (bundle / "議事録").resolve()
    out = tmp_path / "elsewhere"
    assert e.update_settings({"records_dir": str(out)})["records_dir"] == str(out)  # 外の場所はそのまま


def _named(tmp_path, name):
    return write_wav(tmp_path / name, np.concatenate([silence(0.5), tone(2), silence(1.5)]))


def test_records_are_grouped_by_recorded_day(make_engine, tmp_path):
    from datetime import datetime

    e = make_engine()
    root = tmp_path / "Records"
    r = e.add_file(str(_named(tmp_path, "TX02_MIC016_20241221_080125_orig.wav")), wait=True)
    rid, folder = r["record_id"], Path(r["folder"])
    assert folder == root / "2024-12-21" / f"20241221_080125_{rid[:8]}" and (folder / "full.txt").exists()
    live = e.start_live("mic", ticker=False).pipeline.record
    assert Path(live.folder).parent.name == datetime.now().strftime("%Y-%m-%d")
    e.stop_live()
    # 日時を直すとフォルダーも移り、空になった日付のフォルダーは消える
    d = e.set_recorded_at(rid, "2024-12-20T10:00")
    assert Path(d["folder"]) == root / "2024-12-20" / f"20241220_100000_{rid[:8]}"
    assert (Path(d["folder"]) / "full.txt").exists() and not (root / "2024-12-21").exists()
    e.delete(rid)
    assert not (root / "2024-12-20").exists()


def test_organize_old_records(make_engine, tmp_path):
    e = make_engine()
    root = tmp_path / "Records"
    ids = []
    for i in range(3):  # 以前の版の置き方に戻す
        r = e.add_file(str(_named(tmp_path, f"MIC_2024122{i}_080000.wav")), wait=True)
        e.summaries.wait_idle(5)
        e.writer.move(r["record_id"], root / f"20250101_00000{i}_{r['record_id'][:8]}")
        ids.append(r["record_id"])
    assert {p["id"] for p in e.organize_preview()} == set(ids)
    blocked = root / "2024-12-22" / f"20241222_080000_{ids[2][:8]}"  # 移動先がふさがっている
    blocked.mkdir(parents=True)
    r = e.organize_apply()
    assert set(r["moved"]) == set(ids[:2]) and [f["id"] for f in r["failed"]] == [ids[2]]
    for i, rid in enumerate(ids):
        folder = Path(e.store.record(rid).folder)
        assert (folder / "full.txt").exists() and (folder.parent.name == f"2024-12-2{i}" or i == 2)
    blocked.rmdir()
    assert e.organize_apply()["moved"] == [ids[2]] and e.organize_preview() == []


def test_move_failure_keeps_date_fix_and_files(make_engine, tmp_path, monkeypatch):
    from sound_dairy import output

    e = make_engine()
    r = e.add_file(str(_named(tmp_path, "MIC_20241221_080000.wav")), wait=True)

    def locked(a, b):
        raise PermissionError("使用中")

    monkeypatch.setattr(output.os, "rename", locked)
    d = e.set_recorded_at(r["record_id"], "2024-12-20T10:00")
    monkeypatch.undo()
    assert d["folder"] == r["folder"] and d["recorded"]["start"] == "2024-12-20T10:00:00"
    assert (Path(d["folder"]) / "full.txt").exists() and not (tmp_path / "Records" / "2024-12-20").exists()
    assert any("フォルダーを移せません" in (ev.get("message") or "") for ev in e.events)

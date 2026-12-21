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
    assert Path(second["folder"]).parent == new
    assert Path(first["folder"]).parent == tmp_path / "Records"  # これまでの記録は元の場所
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

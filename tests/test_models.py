"""モデルの同梱・ローカル導入（DEV-01: 一括取得かローカル導入を選べる）。"""
import pytest

from pathlib import Path

from sound_dairy.models import import_from, is_installed, model_specs, status
from sound_dairy.settings import Settings


def make_opus(d: Path) -> Path:
    d.mkdir(parents=True)
    for f in ("model.bin", "source.spm", "target.spm"):
        (d / f).write_bytes(b"x")
    return d


def test_bundled_models_are_used_when_user_has_none(tmp_path, monkeypatch):
    bundled = tmp_path / "Program Files" / "models"
    make_opus(bundled / "opus-mt-ja-en")
    monkeypatch.setenv("SOUND_DAIRY_BUNDLED_MODELS", str(bundled))
    s = Settings(models_dir=str(tmp_path / "user"))
    st = {m["key"]: m for m in status(s)}
    assert st["ja-en"]["installed"] and st["ja-en"]["bundled"]
    assert not st["asr"]["installed"] and not st["asr"]["bundled"]
    # 利用者が自分で導入したものを優先する
    make_opus(tmp_path / "user" / "opus-mt-ja-en")
    st = {m["key"]: m for m in status(s)}
    assert st["ja-en"]["installed"] and not st["ja-en"]["bundled"]


def test_import_from_folder(tmp_path):
    src = tmp_path / "usb"
    make_opus(src / "models" / "opus-mt-en-jap")
    w = src / "faster-whisper-small"
    w.mkdir(parents=True)
    (w / "model.bin").write_bytes(b"x")
    (src / "Qwen3-4B-Q4_K_M.gguf").write_bytes(b"gguf")
    (src / "opus-mt-ja-en").mkdir()  # 中身が足りない
    s = Settings(models_dir=str(tmp_path / "user"))
    logs = []
    done = import_from(s, src, log=logs.append)
    assert sorted(done) == ["asr", "en-ja", "summary"]
    assert any("形式が正しくありません" in x for x in logs)
    assert all(is_installed(s, m) for m in model_specs(s) if m.key in done)
    assert (src / "Qwen3-4B-Q4_K_M.gguf").exists()  # 元は残す


def test_serve_models_command(make_engine, tmp_path):
    from sound_dairy.engine import _dispatch

    e = make_engine()
    e.settings.models_dir = str(tmp_path / "m")
    keys = [m["key"] for m in _dispatch(e, "models", {})]
    assert keys == ["asr", "asr-ja", "diar", "ja-en", "en-ja", "summary"]
    src = tmp_path / "src"
    make_opus(src / "opus-mt-ja-en")
    assert _dispatch(e, "models_import", {"path": str(src)}) == ["ja-en"]


def test_bundled_models_found_next_to_embedded_python(tmp_path, monkeypatch):
    """配布版: <配置先>/engine/python.exe と目印があれば <配置先>/models を同梱モデルとして使う。"""
    import sys

    from sound_dairy.settings import BUNDLE_MARKER, bundled_models_path

    monkeypatch.delenv("SOUND_DAIRY_BUNDLED_MODELS", raising=False)
    engine = tmp_path / "LocalTranscript" / "engine"
    engine.mkdir(parents=True)
    exe = engine / "python.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "executable", str(exe))
    assert bundled_models_path() is None  # 目印がなければ開発環境とみなす
    (engine / BUNDLE_MARKER).write_text("")
    assert bundled_models_path() == (tmp_path / "LocalTranscript" / "models").resolve()


def test_portable_data_folder(tmp_path, monkeypatch):
    """ポータブル版: 配布フォルダーに portable.txt があれば、データを配布フォルダーの data に置く。"""
    import sys

    from sound_dairy.settings import BUNDLE_MARKER, PORTABLE_MARKER, app_root

    monkeypatch.delenv("SOUND_DAIRY_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "local"))
    root = tmp_path / "LocalTranscript"
    (root / "engine").mkdir(parents=True)
    (root / "engine" / "python.exe").write_bytes(b"")
    (root / "engine" / BUNDLE_MARKER).write_text("")
    monkeypatch.setattr(sys, "executable", str(root / "engine" / "python.exe"))
    assert app_root() == tmp_path / "local" / "LocalTranscript"  # 目印がなければ通常の場所
    (root / PORTABLE_MARKER).write_text("")
    assert app_root() == (root / "data").resolve()
    assert (root / "data").is_dir() and not list((root / "data").iterdir())


def test_legacy_opus_weights_become_safetensors(tmp_path):
    """古い形式（pytorch_model.bin）だけの OPUS-MT を、変換前に safetensors に書き換える（共有の重みも保存できる）。"""
    torch = pytest.importorskip("torch")
    pytest.importorskip("safetensors")
    from safetensors.torch import load_file

    from sound_dairy.models import _legacy_to_safetensors

    shared = torch.ones(4, 3)
    torch.save({"model.shared.weight": shared, "lm_head.weight": shared, "final_logits_bias": torch.zeros(1, 4)},
               tmp_path / "pytorch_model.bin", _use_new_zipfile_serialization=False)
    _legacy_to_safetensors(tmp_path, log=lambda m: None)
    assert not (tmp_path / "pytorch_model.bin").exists()
    t = load_file(tmp_path / "model.safetensors")
    assert set(t) == {"model.shared.weight", "lm_head.weight", "final_logits_bias"}


def test_direction_specific_model_checks(make_engine, tmp_path):
    from sound_dairy.translate import LocalTranslator
    from sound_dairy.engine import _dispatch

    e = make_engine()
    folder = make_opus(tmp_path / "ja-en")
    e._translator = LocalTranslator({("ja", "en"): folder, ("en", "ja"): tmp_path / "missing"})
    live = e.start_live("mic", directions={"mic": "ja-en"})
    with pytest.raises(RuntimeError, match="missing"):
        _dispatch(e, "set_direction", {"source": "mic", "direction": "en-ja"})
    assert live.pipeline.directions["mic"] == "ja-en"
    e.stop_live()
    (folder / "target.spm").unlink()
    with pytest.raises(RuntimeError, match="ja-en"):
        e.check_models(["ja-en"])
    e.check_models(["off"])


def test_english_model_selection_and_import(tmp_path):
    from sound_dairy.models import M2M_FILES, M2M_FOLDER, english_translation

    s = Settings(models_dir=str(tmp_path / "user"))
    assert english_translation(s).kind == "m2m"
    make_opus(s.models_path() / "opus-mt-en-jap")
    assert english_translation(s).kind == "opus"
    src = tmp_path / "usb" / M2M_FOLDER
    src.mkdir(parents=True)
    for filename in M2M_FILES:
        (src / filename).write_bytes(b"x")
    assert import_from(s, src) == ["en-ja"]
    assert english_translation(s).kind == "m2m"
    (s.models_path() / M2M_FOLDER / "sentencepiece.bpe.model").unlink()
    assert english_translation(s).kind == "opus"

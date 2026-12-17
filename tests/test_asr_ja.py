"""日本語専用モデル（試作）: モデルの見分け方、日英の振り分け、計測の文字誤り率。"""

import numpy as np
import pytest

from conftest import silence, tone, write_wav
from sound_dairy.asr import AsrResult
from sound_dairy.asr_ja import HybridAsr, describe_model
from sound_dairy.bench import cer, edit_distance, load_folder


def touch(folder, *names):
    folder.mkdir(parents=True, exist_ok=True)
    for n in names:
        (folder / n).write_bytes(b"")
    return folder


def test_describe_models(tmp_path):
    z = describe_model(touch(tmp_path / "sherpa-onnx-zipformer-ja-reazonspeech-2024-08-01", "tokens.txt",
                             "encoder-epoch-99-avg-1.onnx", "encoder-epoch-99-avg-1.int8.onnx",
                             "decoder-epoch-99-avg-1.onnx", "joiner-epoch-99-avg-1.int8.onnx"))
    assert z["kind"] == "transducer" and z["model_type"] == "" and z["encoder"].name.endswith(".int8.onnx")
    n = describe_model(touch(tmp_path / "sherpa-onnx-nemo-parakeet-tdt_ctc-0.6b-ja-int8", "tokens.txt",
                             "encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx"))
    assert n["kind"] == "transducer" and n["model_type"] == "nemo_transducer"
    c = describe_model(touch(tmp_path / "sherpa-onnx-nemo-ctc-ja", "tokens.txt", "model.int8.onnx"))
    assert c["kind"] == "nemo_ctc"
    co = describe_model(touch(tmp_path / "sherpa-onnx-cohere-transcribe-2.0-nano-int8", "tokens.txt",
                              "encoder.int8.onnx", "decoder.int8.onnx"))
    assert co["kind"] == "cohere_transcribe"
    q = touch(tmp_path / "sherpa-onnx-qwen3-asr-0.6b-int8", "conv_frontend.onnx", "encoder.int8.onnx", "decoder.int8.onnx")
    touch(q / "tokenizer", "tokenizer.json")
    qd = describe_model(q)
    assert qd["kind"] == "qwen3_asr" and qd["tokenizer"] == q / "tokenizer"
    with pytest.raises(FileNotFoundError):
        describe_model(touch(tmp_path / "empty", "tokens.txt"))


class FakeJa:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, language=None, prompt=None, skip_before=0.0, fast=False):
        self.calls.append((language, skip_before))
        return AsrResult("日本語です。", "ja")


class FakeWhisper:
    def __init__(self, lang):
        self.lang, self.calls = lang, []

    def detect(self, audio):
        return self.lang, 0.9, False

    def transcribe(self, audio, language=None, prompt=None, skip_before=0.0, fast=False):
        self.calls.append(language)
        return AsrResult("English.", language or "en")


def test_hybrid_routes_by_language():
    loads = []
    w = FakeWhisper("en")

    def factory():
        loads.append(1)
        return w

    ja = FakeJa()
    h = HybridAsr(ja, factory)
    audio = np.zeros(16000, np.float32)
    assert h.transcribe(audio, language="ja", skip_before=1.0).text == "日本語です。"
    assert ja.calls == [("ja", 1.0)] and not loads  # 日本語に決まっていれば Whisper を読み込まない
    assert h.transcribe(audio, language="en").text == "English."
    r = h.transcribe(audio, language=None)  # 自動判定は Whisper で判定してから振り分ける
    assert r.language == "en" and r.language_prob == 0.9
    w.lang = "ja"
    assert h.transcribe(audio).language == "ja" and len(ja.calls) == 2
    assert loads == [1]


def test_cer_ignores_punctuation_and_width():
    assert edit_distance("abc", "axc") == 1
    assert cer(["今日は、いい天気ですね。"], ["今日はいい天気ですね"]) == 0.0
    assert cer(["ＡＢＣ"], ["abc"]) == 0.0
    assert cer(["今日はいい天気"], ["今日は悪い天気"]) == pytest.approx(1 / 7)


def test_load_folder(tmp_path):
    write_wav(tmp_path / "a.wav", np.concatenate([silence(0.2), tone(1)]))
    (tmp_path / "a.txt").write_text("こんにちは", encoding="utf-8")
    (tmp_path / "b.txt").write_text("音声なし", encoding="utf-8")
    utts = load_folder(tmp_path)
    assert [u.id for u in utts] == ["a"] and utts[0].reference == "こんにちは"
    assert utts[0].seconds == pytest.approx(1.2, abs=0.05)

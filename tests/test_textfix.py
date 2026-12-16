"""認識結果の後処理: 聞き間違いの定番の除去、置換リスト、用語集。"""

import numpy as np
import pytest

from conftest import EN_AMP, silence, tone, write_wav
from sound_dairy.asr import AsrResult
from sound_dairy.settings import Settings
from sound_dairy.textfix import HallucinationFilter, TextRules, glossary_prompt, parse_replacements


@pytest.mark.parametrize("text", [
    "ご視聴ありがとうございました",
    "ご視聴ありがとうございました。",
    " ご視聴ありがとうございました！ご視聴ありがとうございました ",
    "チャンネル登録よろしくお願いします。ご視聴ありがとうございました。",
    "Thank you for watching!",
    "ＴＨＡＮＫ ＹＯＵ ＦＯＲ ＷＡＴＣＨＩＮＧ.",
])
def test_hallucinations_are_dropped(text):
    assert HallucinationFilter().is_hallucination(text)


@pytest.mark.parametrize("text", [
    "",
    "本日はご視聴ありがとうございました、では次の議題です",  # 文の一部に含まれるだけなら残す
    "ご清聴ありがとうございました",  # 会議で実際に言いうる
    "Thank you",
    "ありがとうございました",
])
def test_real_speech_is_kept(text):
    assert not HallucinationFilter().is_hallucination(text)


def test_replacements():
    rules = parse_replacements(["# コメント", "", "ふじた => 藤田", "re:サウンド ?デイリー => Sound Dairy",
                                "a\\b => c\\d"])
    r = TextRules()
    r.replacements = rules
    assert r.apply("ふじたさんがサウンドデイリーとサウンド デイリーを説明") == "藤田さんがSound DairyとSound Dairyを説明"
    assert r.apply("a\\b") == "c\\d"  # 普通の置換では \ をそのまま扱う


@pytest.mark.parametrize("line", ["矢印なし", " => 空", "re:( => 壊れた正規表現", "re: => 空の正規表現"])
def test_bad_replacement_lines_are_rejected(line):
    with pytest.raises(ValueError, match="置換リストの 1 行目"):
        parse_replacements([line])


def test_glossary_prompt_is_limited():
    assert glossary_prompt([]) is None
    assert glossary_prompt(["藤田", " CTranslate2 ", "藤田", "# メモ"]) == "藤田、CTranslate2。"
    long = glossary_prompt([f"用語{i:03d}" for i in range(200)])
    assert len(long) <= 202


def test_settings_lists_from_cli_and_screen():
    s = Settings()
    s.set_value("glossary", "藤田\n\nCTranslate2\n")
    assert s.glossary == ["藤田", "CTranslate2"]
    s.set_value("replacements", '["ふじた => 藤田"]')
    assert s.replacements == ["ふじた => 藤田"]
    s.set_value("hallucination_extra", ["ご覧いただきありがとうございました"])
    assert s.hallucination_extra == ["ご覧いただきありがとうございました"]
    s.set_value("hallucination_filter", "false")
    assert s.hallucination_filter is False
    with pytest.raises(ValueError):
        s.set_value("replacements", "矢印なし")


def test_engine_applies_rules_to_saved_text(make_engine, tmp_path):
    e = make_engine(interval_min=1)
    e.update_settings({"glossary": ["藤田", "OPUS-MT"], "replacements": ["発話 => 発言"]})
    real = e.fake_asr.transcribe

    def asr(audio, language=None, **kw):
        res = real(audio, language=language, **kw)
        loud = audio[np.abs(audio) > 0.05]
        if len(loud) and abs(float(np.max(np.abs(loud))) - EN_AMP) < 0.05:
            return AsrResult("ご視聴ありがとうございました。", "ja", 0.99)  # 雑音から作られた決まり文句
        return res

    e.fake_asr.transcribe = asr
    wav = write_wav(tmp_path / "a.wav", np.concatenate([silence(1), tone(2), silence(2), tone(2, EN_AMP), silence(2)]))
    r = e.add_file(str(wav), direction="off-ja", wait=True)
    utts = e.store.utterances(r["record_id"])
    assert len(utts) == 1 and utts[0]["text"].startswith("発言")  # 置換済み・決まり文句は残さない
    assert e.fake_asr.calls[0]["prompt"] == "藤田、OPUS-MT。"
    full = next((tmp_path / "Records").rglob("full.txt")).read_text(encoding="utf-8")
    assert "ご視聴" not in full and "発言" in full


def test_filter_can_be_turned_off(make_engine):
    e = make_engine()
    e.update_settings({"hallucination_filter": False})
    assert not e.text_rules.drop("ご視聴ありがとうございました")
    e.update_settings({"hallucination_filter": True, "hallucination_extra": ["独自の決まり文句"]})
    assert e.text_rules.drop("独自の決まり文句。")
    assert Settings.load(e.root / "settings.json").hallucination_extra == ["独自の決まり文句"]

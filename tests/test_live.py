"""ライブ記録: 2 系統の同時入力（IN-02）、区間（TM-01, TM-02）、一時停止、翻訳（TR-02）。"""

from pathlib import Path

import numpy as np
import pytest

from conftest import EN_AMP, JA_AMP, manual_clock, silence, tone
from sound_dairy.pipeline import last_section_index, section_index
from sound_dairy.settings import SAMPLE_RATE


def test_section_rules():
    assert section_index(0, 3600) == 1
    assert section_index(3599.9, 3600) == 1
    assert section_index(3600.0, 3600) == 2  # 境界ちょうどは次の区間
    # TM-02: 9:10 開始、11:27 停止 → 3 区間（最後は 17 分）
    assert last_section_index(2 * 3600 + 17 * 60, 3600) == 3
    # T06: 137 分を 60 分 / 30 分で → 3 / 5 区間
    assert last_section_index(137 * 60, 3600) == 3
    assert last_section_index(137 * 60, 1800) == 5
    assert last_section_index(7200, 3600) == 2  # 境界ちょうどの停止は空の区間を足さない


class Driver:
    """経過時刻を手で進めながら音声を流す。"""

    def __init__(self, engine, mode="both", **kw):
        self.clock, self.mono = manual_clock()
        self.s = engine.start_live(mode, name="設計定例", ticker=False, clock=self.clock, **kw)
        self.t = 0.0

    def play(self, sec, mic=None, pc=None, step=0.1):
        n = int(round(sec / step))
        for i in range(n):
            t0 = self.t
            for src, sig in (("mic", mic), ("pc", pc)):
                if src not in self.s.segmenters:
                    continue
                if sig is None:
                    block = silence(step)
                else:
                    a = int(round(i * step * SAMPLE_RATE))
                    block = sig[a : a + int(round(step * SAMPLE_RATE))]
                    if len(block) < int(round(step * SAMPLE_RATE)):
                        block = np.concatenate([block, silence(step)[len(block):]])
                self.s.feed(src, block, t0)
            self.t += step
            self.mono.t += step
            self.s.tick()

    def settle(self):
        self.s._asr.join(5)
        self.s._tr.join(5)
        self.s.tick()


def test_two_inputs_ordering_and_silence(make_engine):
    e = make_engine(interval_min=1)
    d = Driver(e, directions={"mic": "ja-en", "pc": "en-ja"})
    d.play(5)  # 両方無音 → 認識処理なし
    assert e.fake_asr.calls == []
    d.play(2, mic=tone(2, JA_AMP))  # マイクのみ
    d.play(2)
    d.play(2, pc=tone(2, EN_AMP))  # PC のみ
    d.play(2)
    d.play(2, mic=tone(2, JA_AMP), pc=tone(2, EN_AMP))  # 同時
    d.play(2)
    d.settle()
    info = e.stop_live()
    utts = e.store.utterances(info["record_id"])
    assert [u["source"] for u in utts] == ["mic", "pc", "mic", "pc"]  # 同時刻はマイクが先
    assert utts[0]["language"] == "ja" and utts[1]["language"] == "en"
    assert all(u["tr_status"] == "ok" for u in utts)
    assert utts[0]["tr_text"].startswith("<en>") and utts[1]["tr_text"].startswith("<ja>")
    folder = Path(info["folder"])
    tr = (folder / "001_transcript.md").read_text(encoding="utf-8")
    assert tr.splitlines()[0].startswith("設計定例　｜　区間 01　｜　")
    assert "] マイク　発話" in tr and "] PC音声　Speech" in tr
    bl = (folder / "001_bilingual.md").read_text(encoding="utf-8")
    assert "　→ <en>発話" in bl
    assert (folder / "full.txt").exists()


def test_mic_silent_pc_still_recorded(make_engine):
    """F-03: マイクが無音でも PC 側の会話は記録する。"""
    e = make_engine()
    d = Driver(e)
    d.play(3, pc=tone(3, EN_AMP))
    d.play(2)
    d.settle()
    info = e.stop_live()
    assert [u["source"] for u in e.store.utterances(info["record_id"])] == ["pc"]


def test_boundary_crossing_utterance_and_partial_last_section(make_engine):
    e = make_engine(interval_min=1)
    d = Driver(e, mode="mic")
    d.play(58)
    d.play(5, mic=tone(5))  # 58 秒から 63 秒まで（境界 60 秒をまたぐ）
    d.play(2)
    d.settle()
    d.play(20, mic=None)  # 85 秒で停止
    info = e.stop_live()
    rid = info["record_id"]
    secs = e.store.sections(rid)
    assert [s["idx"] for s in secs] == [1, 2]
    assert [u["section"] for u in e.store.utterances(rid)] == [1]  # 開始時刻の区間に一度だけ
    assert secs[1]["note"] == "発話なし" and secs[1]["t_end"] == pytest.approx(85, abs=0.2)
    folder = Path(info["folder"])
    assert (folder / "001_transcript.md").exists()
    assert not (folder / "002_transcript.md").exists()  # 空のファイルは作らない


def test_pause_excludes_audio_and_shifts_clock(make_engine):
    """一時停止中の会話は本文にも訳文にも入らず、区間の時計も進まない。"""
    e = make_engine(interval_min=1)
    d = Driver(e, mode="mic")
    d.play(10)
    d.s.pause()
    for _ in range(300):  # 30 秒間の会話（取り込まれない）
        d.s.feed("mic", tone(0.1), None)
        d.mono.t += 0.1
        d.s.tick()
    d.s.resume()
    assert d.clock.now() == pytest.approx(10.0)
    d.t = d.clock.now()
    d.play(2, mic=tone(2))
    d.play(2)
    d.settle()
    info = e.stop_live()
    utts = e.store.utterances(info["record_id"])
    assert len(utts) == 1 and utts[0]["t_start"] == pytest.approx(10.0, abs=0.6)
    rec = e.store.record(info["record_id"])
    assert len(rec.anchors) == 2  # 開始と再開


def test_long_speech_interim_and_provisional_translation(make_engine):
    """30 秒続けて話しても、話し終える前に暫定文と仮訳が出る（T04）。"""
    e = make_engine()
    d = Driver(e, mode="mic", directions={"mic": "ja-en"})
    d.play(30, mic=tone(30))
    d.s._asr.join(5)
    d.s._tr.join(5)
    kinds = [ev["type"] for ev in e.events]
    assert "interim" in kinds
    prov = [ev for ev in e.events if ev["type"] == "translation" and ev.get("provisional")]
    assert prov, "話し終える前に仮訳が出ること"
    finals_before_end = [ev for ev in e.events if ev["type"] == "final"]
    assert len(finals_before_end) == 1  # 20 秒で途中確定
    d.play(2)
    d.settle()
    info = e.stop_live()
    utts = e.store.utterances(info["record_id"])
    assert len(utts) == 2
    second_call = [c for c in e.fake_asr.calls if c["skip_before"] > 0]
    assert second_call and second_call[-1]["prompt"]  # 前の本文を文脈に使う


def test_translation_failure_is_retried_and_text_kept(make_engine):
    """T05: 翻訳が止まっても原文は残り、再試行で同じ行に訳が戻る。"""
    e = make_engine()
    e.fake_tr.fail = 1
    d = Driver(e, mode="mic", directions={"mic": "ja-en"})
    d.play(2, mic=tone(2))
    d.play(2)
    d.settle()
    info = e.stop_live()
    u = e.store.utterances(info["record_id"])[0]
    assert u["text"] and u["tr_status"] == "ok"
    assert any(ev["type"] == "translation_failed" for ev in e.events)


def test_translation_off_keeps_text_only(make_engine):
    e = make_engine()
    d = Driver(e, mode="mic", directions={"mic": "off-ja"})
    d.play(2, mic=tone(2))
    d.play(2)
    d.settle()
    info = e.stop_live()
    assert e.fake_tr.calls == 0
    assert e.fake_asr.calls[-1]["language"] == "ja"
    assert not (Path(info["folder"]) / "001_bilingual.md").exists()


def test_input_lost_keeps_other_input(make_engine):
    e = make_engine()
    d = Driver(e)
    d.s.input_lost("mic", "デバイスが切断されました")
    d.play(2, mic=tone(2), pc=tone(2, EN_AMP))
    d.play(2)
    d.settle()
    assert d.s.state == "listening"
    info = e.stop_live()
    assert [u["source"] for u in e.store.utterances(info["record_id"])] == ["pc"]
    assert "入力の欠落あり" in e.store.sections(info["record_id"])[0]["note"]


def test_summary_written_after_section_close(make_engine):
    e = make_engine()
    d = Driver(e, mode="mic")
    d.play(2, mic=tone(2))
    d.play(2)
    d.settle()
    info = e.stop_live()
    assert e.summaries.wait_idle(5)
    text = (Path(info["folder"]) / "001_summary.md").read_text(encoding="utf-8")
    assert "AI生成・要確認" in text and "## 決定事項" in text
    assert "](001_transcript.md#u-" in text  # 時刻から本文へ移動できる
    assert "99:99:99" not in text  # 本文にない時刻は捨てる


def test_burst_delivery_without_timestamps_is_not_split(make_engine):
    """取得側の遅れで音声がまとめて届いても、1 つの発話として扱う。"""
    e = make_engine()
    clock, mono = manual_clock()
    s = e.start_live("mic", ticker=False, clock=clock)
    audio = np.concatenate([silence(0.5), tone(2), silence(1.5)])
    mono.t = 4.0  # 4 秒分がまとめて届く
    for i in range(0, len(audio), 1600):
        s.feed("mic", audio[i:i + 1600])
    s._asr.join(5)
    info = e.stop_live()
    utts = e.store.utterances(info["record_id"])
    # 最初のブロックの到着時刻（4.0 - 0.1 秒）を起点に、以降はサンプル数で連続させる
    assert len(utts) == 1 and utts[0]["t_start"] == pytest.approx(3.9 + 0.5, abs=0.1)


def test_missing_audio_without_timestamps_resyncs_to_clock(make_engine):
    """ループバックは再生音がない間は届かない。その間も時計は進む。"""
    e = make_engine()
    clock, mono = manual_clock()
    s = e.start_live("pc", ticker=False, clock=clock)
    for _ in range(10):
        mono.t += 0.1
        s.feed("pc", silence(0.1))
    mono.t = 30.0  # 29 秒間なにも届かない
    for i in range(30):
        mono.t += 0.1
        s.feed("pc", tone(0.1, 0.3) if i < 20 else silence(0.1))
    for _ in range(20):
        mono.t += 0.1
        s.feed("pc", silence(0.1))
    s._asr.join(5)
    info = e.stop_live()
    u = e.store.utterances(info["record_id"])[0]
    assert u["t_start"] == pytest.approx(30.0, abs=0.3)


def test_processing_stall_with_arrival_times_is_not_split(make_engine):
    """処理が詰まって音声がまとめて処理されても、受け取った時刻があれば発話は切れない。"""
    import time as _time

    e = make_engine()
    clock, mono = manual_clock()
    s = e.start_live("mic", ticker=False, clock=clock)
    audio = np.concatenate([silence(0.5), tone(3), silence(1.5)])
    blocks = [audio[i:i + 1600] for i in range(0, len(audio), 1600)]
    for b in blocks[:15]:  # 1.5 秒は普通に届く
        mono.t += 0.1
        s.feed("mic", b, arrived=_time.monotonic())
    stall = 1.5  # 処理が 1.5 秒止まり、その間に届いていた音声をまとめて処理する
    mono.t += stall
    for k, b in enumerate(blocks[15:]):
        late = max(0.0, stall - (k + 1) * 0.1)
        if late == 0.0:
            mono.t += 0.1
        s.feed("mic", b, arrived=_time.monotonic() - late)
    s._asr.join(5)
    info = e.stop_live()
    utts = e.store.utterances(info["record_id"])
    assert len(utts) == 1 and utts[0]["text"] == "発話2.8秒です。"  # 止まらなかったときと同じ


def test_short_audio_loss_during_speech_is_filled(make_engine):
    """機器からの音声が少し欠けても（0.6 秒）、発話を途中で確定させない。"""
    e = make_engine()
    clock, mono = manual_clock()
    s = e.start_live("mic", ticker=False, clock=clock)
    for b in [silence(0.5), tone(1.0)]:
        for i in range(0, len(b), 1600):
            mono.t += 0.1
            s.feed("mic", b[i:i + 1600])
    mono.t += 0.6  # 0.6 秒分が届かない
    for b in [tone(1.0), silence(1.5)]:
        for i in range(0, len(b), 1600):
            mono.t += 0.1
            s.feed("mic", b[i:i + 1600])
    s._asr.join(5)
    info = e.stop_live()
    assert len(e.store.utterances(info["record_id"])) == 1


def test_language_change_applies_after_current_speech(make_engine):
    e = make_engine()
    d = Driver(e, mode="mic", directions={"mic": "ja-en"})
    d.play(1, mic=tone(1))
    d.s.set_direction("mic", "en-ja")
    d.play(2)
    d.play(1, mic=tone(1, EN_AMP))
    d.play(2)
    rows = e.store.utterances(e.stop_live()["record_id"])
    assert [row["direction"] for row in rows] == ["ja-en", "en-ja"]
    assert [row["tr_text"][:4] for row in rows] == ["<en>", "<ja>"]


def test_pc_playback_ends_without_silence_blocks(make_engine):
    e = make_engine()
    d = Driver(e, mode="pc", directions={"pc": "en-ja"})
    d.play(2, pc=tone(2, EN_AMP))
    d.mono.t += 0.6
    d.s.tick()
    assert d.s.segmenters["pc"].in_speech
    d.mono.t += 0.6
    d.s.tick()
    d.settle()
    assert not d.s.segmenters["pc"].in_speech
    assert any(ev["type"] == "translation" and not ev["provisional"] for ev in e.events)
    assert e.stop_live()["utterances"] == 1


def test_stop_drains_retry_before_final_sweep(make_engine, monkeypatch):
    import threading

    e = make_engine()
    d = Driver(e, mode="mic", directions={"mic": "ja-en"})
    retrying, release = threading.Event(), threading.Event()
    translate = e.fake_tr.translate
    e.fake_tr.fail = 1

    def gate(*args):
        if e.fake_tr.calls == 1:
            retrying.set()
            release.wait(5)
        return translate(*args)

    monkeypatch.setattr(e.fake_tr, "translate", gate)
    d.play(2, mic=tone(2))
    d.play(2)
    assert retrying.wait(5)
    try:
        with pytest.raises(TimeoutError):
            d.s.stop(timeout=0.01)
        assert not any(ev["type"] == "record_finished" for ev in e.events)
    finally:
        release.set()
    assert e.stop_live()["untranslated"] == 0
    assert e.fake_tr.calls == 2

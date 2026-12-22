"""自分の声の登録と、次の録音での自動の名前付け。"""

import numpy as np
import pytest

from conftest import silence, tone, write_wav
from sound_dairy.diarize import SpeakerTurn
from sound_dairy.myvoice import find_me
from sound_dairy.settings import Settings


def vec(*v):
    a = np.zeros(8)
    a[:len(v)] = v
    return a / np.linalg.norm(a)


ME, OTHER = vec(1, 0.1), vec(0.1, 1)


def near(base, sim):
    """base との近さが sim のベクトル。"""
    side = np.zeros(8)
    side[7] = 1.0
    return sim * base + np.sqrt(1 - sim ** 2) * side


class Voices:
    """話者 1・2 の声を差し替えられる判別器。"""
    voices = {}
    voice_model = "m1"

    def process(self, audio, num_speakers=0, threshold=0.5, progress=None, max_speakers=0):
        return [SpeakerTurn(0, 3, 1), SpeakerTurn(3, 60, 2)]


@pytest.fixture
def conv(tmp_path):
    return write_wav(tmp_path / "会議.wav", np.concatenate([silence(0.5), tone(2), silence(1.5), tone(2), silence(1)]))


def names(e, rid):
    return e.record_detail(rid)["speaker_names"]


def run(e, conv, voices, model="m1"):
    Voices.voices, Voices.voice_model = voices, model
    return e.add_file(str(conv), wait=True)["record_id"]


def test_find_me_is_careful():
    assert find_me({1: (20, near(ME, 0.8)), 2: (20, OTHER)}, [ME]) == (1, pytest.approx(0.8))
    assert find_me({1: (20, near(ME, 0.64))}, [ME]) is None  # 近さが足りない
    assert find_me({1: (3, ME)}, [ME]) is None  # 短すぎる
    assert find_me({1: (20, near(ME, 0.80)), 2: (20, near(ME, 0.78))}, [ME]) is None  # どちらか決められない
    assert find_me({1: (20, near(ME, 0.5))}, [ME, near(ME, 0.5)]) == (1, pytest.approx(1.0))  # いちばん近い登録と比べる
    assert find_me({1: (20, ME)}, []) is None and find_me({}, [ME]) is None
    assert find_me({1: (20, ME)}, [np.ones(3)]) is None  # 長さの違う特徴とは比べない


def test_register_then_named_automatically(make_engine, conv):
    e = make_engine(diarizer_factory=Voices)
    first = run(e, conv, {1: (20, OTHER), 2: (20, ME)})
    assert names(e, first) == {}  # 登録前は付けない
    st = e.my_voice_add(first, 2)
    assert [v["label"] for v in st["voices"]] == ["会議"] and not st["unlike"]
    assert names(e, first) == {"2": "自分"}
    assert "自分" in e.writer.write_full(first).read_text(encoding="utf-8")

    second = run(e, conv, {1: (20, near(ME, 0.8)), 2: (20, OTHER)})
    d = e.record_detail(second)
    assert d["speaker_names"] == {"1": "自分"} and d["me"] == {"speaker": 1, "score": 0.8, "auto": True}
    assert "自分" in (e.writer.write_full(second)).read_text(encoding="utf-8")
    assert names(e, run(e, conv, {1: (20, OTHER), 2: (20, near(ME, 0.6))})) == {}  # 確信が持てない
    assert names(e, run(e, conv, {1: (20, ME)}, model="m2")) == {}  # 別のモデルの特徴
    e.my_voice_clear()
    assert e.my_voice_state()["voices"] == [] and e.record_detail(second)["voices"] == {}
    assert names(e, second) == {"1": "自分"}  # 付けた名前は残る
    assert names(e, run(e, conv, {1: (20, ME)})) == {}


def test_corrections_and_regroup(make_engine, conv):
    e = make_engine(diarizer_factory=Voices)
    a = run(e, conv, {1: (20, OTHER), 2: (20, ME)})  # 登録前の記録
    e.my_voice_add(run(e, conv, {1: (20, ME), 2: (20, OTHER)}), 1)
    Voices.voices = {1: (20, OTHER), 2: (20, ME)}
    e.regroup_speakers(a, wait=True)  # 以前の記録は分け直しで反映
    assert names(e, a) == {"2": "自分"}
    # 分け直しで番号が入れ替わっても、声の合う話者 1 人だけに付く
    Voices.voices = {1: (20, ME), 2: (20, OTHER)}
    e.regroup_speakers(a, wait=True)
    assert names(e, a) == {"1": "自分"}
    # 手で直したら、分け直しても自動では付け直さない
    e.rename_speakers(a, {"1": "", "2": "田中"})
    e.regroup_speakers(a, wait=True)
    assert names(e, a) == {"2": "田中"}
    # 自動で付いたままほかの人の名前だけを付けても、自動の印は残る
    b = run(e, conv, {1: (20, ME), 2: (20, OTHER)})
    e.rename_speakers(b, {"1": "自分", "2": "佐藤"})
    assert e.record_detail(b)["me"]["auto"]
    # 手で付けた名前は、声が合っても変えない
    c = run(e, conv, {1: (20, OTHER), 2: (20, OTHER)})
    e.rename_speakers(c, {"1": "山田"})
    Voices.voices = {1: (20, ME), 2: (20, OTHER)}
    e.regroup_speakers(c, wait=True)
    assert names(e, c) == {"1": "山田"}


def test_register_limits(make_engine, conv):
    e = make_engine(diarizer_factory=Voices)
    r = run(e, conv, {1: (3, ME), 2: (20, OTHER)})
    with pytest.raises(ValueError, match="短すぎ"):
        e.my_voice_add(r, 1)
    with pytest.raises(ValueError, match="分け直す"):
        e.my_voice_add(r, 9)
    e.my_voice_add(r, 2)
    r2 = run(e, conv, {1: (20, ME)})
    assert e.my_voice_add(r2, 1)["unlike"]  # 登録済みの声と似ていない
    # 選び直すと、同じ記録の登録は置き換わり、名前も 1 人だけ
    r3 = run(e, conv, {1: (20, ME), 2: (20, OTHER)})
    e.my_voice_add(r3, 1)
    n = len(e.my_voice_state()["voices"])
    e.my_voice_add(r3, 2)
    assert len(e.my_voice_state()["voices"]) == n and names(e, r3) == {"2": "自分"}
    # 記録を消しても登録は残り、その記録の声の特徴は消える
    e.delete(r3)
    assert len(e.my_voice_state()["voices"]) == n and e.store.speaker_voices(r3) == []
    e.my_voice_remove(e.my_voice_state()["voices"][0]["id"])
    assert len(e.my_voice_state()["voices"]) == n - 1


def test_name_setting():
    s = Settings()
    s.set_value("my_name", "  山田  太郎 ")
    assert s.my_name == "山田 太郎"
    with pytest.raises(ValueError, match="表示名"):
        s.set_value("my_name", "")

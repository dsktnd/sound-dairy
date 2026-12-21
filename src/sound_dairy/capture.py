"""試作用の音声取得（CLI のライブ記録用）。

本番の画面アプリでは C#／WASAPI で取得し、エンジンへ渡す（DEV-01）。ここでは第1段階の試作として
soundcard ライブラリを使い、Windows ではマイクと出力機器のループバック（PC再生音）を共有モードで取得する。
利用者が「開始」するまで入力を開かず、停止・一時停止で直ちに閉じる。
"""

from __future__ import annotations

import queue
import sys
import threading
import time
from typing import Callable, Dict, List, Optional

import numpy as np

from .settings import SAMPLE_RATE

BLOCK = 1600  # 0.1 秒


def _sc():
    try:
        import soundcard
    except ImportError as e:
        raise RuntimeError("ライブ記録の試作には soundcard が必要です（pip install 'sound-dairy[live]'）") from e
    return soundcard


def list_devices() -> Dict[str, List[str]]:
    sc = _sc()
    return {
        "mic": [m.name for m in sc.all_microphones(include_loopback=False)],
        "pc": [s.name for s in sc.all_speakers()],
    }


def open_device(source: str, name: Optional[str]):
    sc = _sc()
    if source == "mic":
        return sc.get_microphone(name) if name else sc.default_microphone()
    if sys.platform == "darwin":
        raise RuntimeError("macOS では音声入力をマイクのみにしてください。PC再生音の直接取得は非対応です。")
    speaker = sc.get_speaker(name) if name else sc.default_speaker()
    # 選択した出力機器で再生される音をループバックで取得する（通知や別アプリの音も含まれる）
    return sc.get_microphone(str(speaker.name), include_loopback=True)


class CaptureThread:
    """1 つの入力機器から音声を取り続ける。

    機器からの読み取り（reader）と、発話検出などの処理（consumer）は別のスレッドにする。処理が一瞬
    詰まっても読み取りを止めないため（止めると Windows の音声バッファがあふれ、音声が欠ける）。
    受け取った時刻を音声と一緒に渡し、処理が遅れて届いても音声の時刻がずれないようにする。
    """

    MAX_BACKLOG = 600  # 60 秒分。これを超えたら古い音声から捨てる（処理が止まっているとき）

    def __init__(self, source: str, device_name: Optional[str],
                 on_audio: Callable[..., None],
                 on_error: Callable[[str, str], None]):
        self.source = source
        self.device = open_device(source, device_name)
        self.on_audio = on_audio
        self.on_error = on_error
        self._stop = threading.Event()
        self._q: "queue.Queue" = queue.Queue(self.MAX_BACKLOG)
        self._reader = threading.Thread(target=self._read, name=f"capture-{source}", daemon=True)
        self._consumer = threading.Thread(target=self._consume, name=f"feed-{source}", daemon=True)
        self.last_audio = time.monotonic()  # 最後に機器から音声を受け取った時刻（止まっていないかの確認用）
        self.stats = {"blocks": 0, "dropped": 0}

    @property
    def name(self) -> str:
        return self.device.name

    @property
    def backlog(self) -> int:
        return self._q.qsize()

    def start(self) -> None:
        self.last_audio = time.monotonic()
        self._reader.start()
        self._consumer.start()

    def stop(self) -> None:
        self._stop.set()
        if self._reader.ident is not None:
            self._reader.join(timeout=2)
        if self._consumer.is_alive():
            # 読み取りの停止後も、取得済みの音声は末尾まで渡す。
            # 一時停止時は LiveSession 側がすでに入力を拒否している。
            try:
                self._q.put_nowait(None)
            except queue.Full:
                pass
            self._consumer.join(timeout=5)

    def _read(self) -> None:
        try:
            with self.device.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=BLOCK) as rec:
                while not self._stop.is_set():
                    data = rec.record(numframes=BLOCK)
                    if self._stop.is_set():
                        break
                    if not len(data):
                        continue
                    now = time.monotonic()
                    self.last_audio = now
                    self.stats["blocks"] += 1
                    item = (np.asarray(data, dtype=np.float32).mean(axis=1), now)
                    try:
                        self._q.put_nowait(item)
                    except queue.Full:  # 処理が止まっている。古い音声を捨てて新しい音声を入れる
                        try:
                            self._q.get_nowait()
                        except queue.Empty:
                            pass
                        self.stats["dropped"] += 1
                        self._q.put_nowait(item)
        except Exception as e:  # noqa: BLE001  機器の切断・権限不足
            if not self._stop.is_set():
                self.on_error(self.source, str(e))
        finally:
            try:
                self._q.put_nowait(None)
            except queue.Full:
                pass

    def _consume(self) -> None:
        while True:
            try:
                item = self._q.get(timeout=0.2)
            except queue.Empty:
                # キューが満杯で終端を追加できなかった場合。
                if self._stop.is_set() or not self._reader.is_alive():
                    return
                continue
            if item is None:
                return
            samples, arrived = item
            try:
                self.on_audio(self.source, samples, arrived)
            except Exception as e:  # noqa: BLE001  処理の失敗で音声の取得を止めない
                from .diag import diag

                diag.error(f"音声の処理に失敗（{self.source}）: {type(e).__name__}: {e}")

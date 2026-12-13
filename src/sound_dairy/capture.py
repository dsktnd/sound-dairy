"""試作用の音声取得（CLI のライブ記録用）。

本番の画面アプリでは C#／WASAPI で取得し、エンジンへ渡す（DEV-01）。ここでは第1段階の試作として
soundcard ライブラリを使い、Windows ではマイクと出力機器のループバック（PC再生音）を共有モードで取得する。
利用者が「開始」するまで入力を開かず、停止・一時停止で直ちに閉じる。
"""

from __future__ import annotations

import threading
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
    speaker = sc.get_speaker(name) if name else sc.default_speaker()
    # 選択した出力機器で再生される音をループバックで取得する（通知や別アプリの音も含まれる）
    return sc.get_microphone(str(speaker.name), include_loopback=True)


class CaptureThread:
    def __init__(self, source: str, device_name: Optional[str],
                 on_audio: Callable[[str, np.ndarray], None],
                 on_error: Callable[[str, str], None]):
        self.source = source
        self.device = open_device(source, device_name)
        self.on_audio = on_audio
        self.on_error = on_error
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name=f"capture-{source}", daemon=True)

    @property
    def name(self) -> str:
        return self.device.name

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2)

    def _run(self) -> None:
        try:
            with self.device.recorder(samplerate=SAMPLE_RATE, channels=1, blocksize=BLOCK) as rec:
                while not self._stop.is_set():
                    data = rec.record(numframes=BLOCK)
                    if len(data):
                        self.on_audio(self.source, np.asarray(data, dtype=np.float32).mean(axis=1))
        except Exception as e:  # noqa: BLE001  機器の切断・権限不足
            if not self._stop.is_set():
                self.on_error(self.source, str(e))

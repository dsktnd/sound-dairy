"""日英の短い音声を同時に送り、ローカルの実モデルと出力ファイルを検査する。"""

import argparse
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from sound_dairy.engine import Engine, offline_mode
from sound_dairy.settings import SAMPLE_RATE, Settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ja", type=Path, help="日本語の短い発話")
    parser.add_argument("en", type=Path, help="英語の短い発話")
    args = parser.parse_args()
    offline_mode()
    from faster_whisper.audio import decode_audio

    block = SAMPLE_RATE // 10
    audio = {src: np.pad(decode_audio(str(path)), (4 * block, 15 * block))
             for src, path in (("mic", args.ja), ("pc", args.en))}

    def report(event):
        if event["type"] in ("final", "translation", "interim", "error", "translation_failed"):
            print(f'{time.monotonic() - start:.2f}s', event["type"], event.get("source"),
                  event.get("text", event.get("message", "")), flush=True)

    with TemporaryDirectory() as tmp:
        settings = Settings.load()
        settings.records_dir = tmp
        engine = Engine(settings, root=Path(tmp), emit=report, start_summaries=False)
        try:
            session = engine.start_live("both", directions={"mic": "auto", "pc": "auto"})
            start = time.monotonic()
            for offset in range(0, max(map(len, audio.values())), block):
                for src, samples in audio.items():
                    if offset < len(samples):
                        session.feed(src, samples[offset:offset + block], t_start=offset / SAMPLE_RATE)
                time.sleep(max(0, start + (offset + block) / SAMPLE_RATE - time.monotonic()))
            info = engine.stop_live()
            rows = engine.store.utterances(info["record_id"])
            assert {(r["source"], r["language"]) for r in rows} == {("mic", "ja"), ("pc", "en")}
            assert all(r["tr_text"] and r["tr_status"] == "ok" for r in rows)
            saved = "\n".join(p.read_text(encoding="utf-8")
                              for p in Path(info["folder"]).glob("*_bilingual.md"))
            assert all(r["tr_text"] in saved and r["text"] in saved for r in rows)
            print("両方向の言語判定・翻訳・保存 OK。訳の意味は表示された対訳で確認してください。")
        finally:
            engine.close()


if __name__ == "__main__":
    main()

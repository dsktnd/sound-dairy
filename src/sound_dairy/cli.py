"""試作・検証用のコマンドライン。画面アプリ（C#）からは `sound-dairy serve` を使う。"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path
from typing import List, Optional

from .settings import DIRECTION_LABELS, DIRECTIONS, Settings, app_root


class ConsolePrinter:
    """エンジンのイベントを端末に表示する。"""

    def __init__(self, quiet: bool = False):
        self.quiet = quiet
        self.tty = sys.stderr.isatty()
        self._lock = threading.Lock()
        self._progress = False

    def _out(self, text: str) -> None:
        with self._lock:
            if self._progress:
                sys.stderr.write("\n")
                self._progress = False
            print(text, file=sys.stderr, flush=True)

    def __call__(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "progress":
            if self.quiet:
                return
            from .output import fmt_pos

            line = f"\r  処理中 {fmt_pos(ev['position'])} / {fmt_pos(ev['duration'])}（{ev['percent']:.1f}%）"
            with self._lock:
                sys.stderr.write(line if self.tty else line.strip() + "\n")
                sys.stderr.flush()
                self._progress = self.tty
        elif t == "interim":
            if self.tty and not self.quiet:
                self._out(f"  （認識中）[{ev['time']}] {ev['source_label']}　{ev['text']}")
        elif t == "final":
            mark = "［言語要確認］" if ev.get("language_uncertain") else ""
            self._out(f"[{ev['time']}] {ev['source_label']}　{mark}{ev['text']}")
        elif t == "translation":
            if ev.get("provisional"):
                if self.tty and not self.quiet:
                    self._out(f"  （暫定訳）{ev['text']}")
            else:
                self._out(f"　→ {ev['text']}")
        elif t == "translation_failed":
            self._out(f"　→ （翻訳失敗・再試行）{ev['message']}")
        elif t == "section_closed":
            if not self.quiet:
                self._out(f"■ 区間 {ev['section']:02d} を保存しました（{ev['status'] or '発話なし'}）")
        elif t == "summary_done":
            if not self.quiet:
                self._out(f"■ 区間 {ev['section']:02d} の要約を保存しました: {ev['path']}")
        elif t == "summary_failed":
            self._out(f"■ 区間 {ev['section']:02d} の要約に失敗しました（本文は保存済み）: {ev['error']}")
        elif t in ("summary_held", "delay", "state", "file_held", "file_resumed", "file_queued",
                   "status", "recovered", "input_restored"):
            if not self.quiet:
                msg = ev.get("status") or ev.get("state") or ev.get("message") or ev.get("reason") or t
                if t == "recovered":
                    msg = f"異常終了した記録を復旧しました: {ev['record_id'][:8]}"
                if t == "summary_held":
                    msg = f"要約を保留中（{ev.get('reason', '')}）"
                self._out(f"・{msg}")
        elif t == "error":
            self._out(f"エラー: {ev.get('message')}")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="sound-dairy", description="端末内で完結する日英の文字起こし・翻訳・要約")
    ap.add_argument("--home", help="データの保存場所（既定: %%LOCALAPPDATA%%\\LocalTranscript）")
    ap.add_argument("-q", "--quiet", action="store_true", help="進捗表示を抑える")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, direction_flags):
        p.add_argument("-n", "--name", help="記録名（既定: 日時またはファイル名）")
        p.add_argument("-i", "--interval", type=int, help="区切り間隔（分, 1～240。既定: 60）")
        p.add_argument("-o", "--output", help="保存先（既定: <データ>\\Records）")
        for flag, help_ in direction_flags:
            p.add_argument(flag, choices=DIRECTIONS, help=help_)

    p = sub.add_parser("file", help="録音済みファイルを文字起こし・翻訳・要約する")
    p.add_argument("path")
    common(p, [("--direction", "翻訳方向（auto/ja-en/en-ja/off/off-ja/off-en）")])
    p.add_argument("--no-wait-summary", action="store_true", help="要約の完了を待たずに終了する")

    p = sub.add_parser("live", help="マイク・PC再生音をリアルタイムに記録する（試作）")
    p.add_argument("-m", "--mode", choices=["mic", "pc", "both"], default="both",
                   help="mic=マイクのみ / pc=PC再生音のみ / both=両方（既定）")
    common(p, [("--mic-direction", "マイクの翻訳方向"), ("--pc-direction", "PC音声の翻訳方向")])
    p.add_argument("--mic-device")
    p.add_argument("--pc-device")

    p = sub.add_parser("history", help="記録の一覧（記録名・本文で検索）")
    p.add_argument("-s", "--search")
    p = sub.add_parser("show", help="記録の区間・保存状態を表示")
    p.add_argument("record")
    p = sub.add_parser("export", help="記録のファイルを出力し直す")
    p.add_argument("record")
    p = sub.add_parser("summarize", help="失敗・未作成の要約を再実行（--section で区間指定）")
    p.add_argument("record")
    p.add_argument("--section", type=int)
    p = sub.add_parser("retranslate", help="発話の言語・原文を直して再翻訳する")
    p.add_argument("utterance")
    p.add_argument("--lang", choices=["ja", "en"])
    p.add_argument("--text")
    p = sub.add_parser("delete", help="記録を削除する（入力元の録音ファイルは消さない）")
    p.add_argument("record")
    p.add_argument("-y", "--yes", action="store_true")
    p = sub.add_parser("models", help="モデルの導入状況を表示・初回取得する")
    p.add_argument("--download", nargs="*", metavar="KEY", help="取得するモデル（asr asr-ja ja-en en-ja summary。省略で全部）")
    sub.add_parser("devices", help="入力機器の一覧（試作）")
    p = sub.add_parser("selftest", help="同梱ライブラリの自己診断（ネットワーク接続なし）")
    p.add_argument("--require-llama", action="store_true", help="要約（llama.cpp）も必須にする")
    p.add_argument("--require-capture", action="store_true", help="音声の取得（soundcard）も必須にする")
    p.add_argument("--require-ja", action="store_true", help="日本語専用モデルの実行部品（sherpa-onnx）も必須にする")
    p = sub.add_parser("import-models", help="フォルダーからモデルを導入する（ローカル導入）")
    p.add_argument("path")
    p = sub.add_parser("config", help="設定の表示・変更（例: interval_min=30 vad.start_threshold=0.5）")
    p.add_argument("assign", nargs="*")
    p = sub.add_parser("serve", help="画面アプリ用の処理プロセスとして起動（標準入出力の JSON Lines）")
    p.add_argument("--demo", action="store_true", help="モデルなしで動くデモ（画面の開発・試験用）")
    p = sub.add_parser("bench", help="音声認識の速さと精度（文字誤り率）を計測する")
    p.add_argument("--fleurs", metavar="LANG", help="FLEURS のテストデータを取得して使う（例: ja_jp）")
    p.add_argument("--folder", help="音声と同名の .txt（正解）を置いたフォルダー")
    p.add_argument("-n", "--limit", type=int, default=30, help="使う発話の数")
    p.add_argument("--engine", action="append", required=True,
                   help="whisper:small / whisper:small:beam1 / sherpa:<フォルダー>（複数指定可）")
    p.add_argument("--threads", type=int, default=0)
    p.add_argument("--json", help="結果の JSON の保存先")
    p.add_argument("--markdown", help="結果の表（Markdown）の保存先")
    p = sub.add_parser("web", help="ブラウザで操作する画面を起動する（ポータブル版の起動方法）")
    p.add_argument("--port", type=int, default=8765, help="待ち受ける番号（使用中なら空いている番号を使う）")
    p.add_argument("--no-browser", action="store_true", help="ブラウザを自動で開かない")
    p.add_argument("--tab", action="store_true",
                   help="専用ウインドウではなく、普段のブラウザのタブで開く")
    p.add_argument("--demo", action="store_true", help="モデル・音声機器なしで動くデモ")
    return ap


def load_settings(args) -> Settings:
    s = Settings.load()
    if getattr(args, "interval", None):
        s.interval_min = args.interval
    if getattr(args, "output", None):
        s.records_dir = args.output
    for flag in ("direction", "mic_direction", "pc_direction"):
        v = getattr(args, flag, None)
        if v:
            setattr(s, "file_direction" if flag == "direction" else flag, v)
    s.validate()
    return s


def main(argv: Optional[List[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        # パイプ・ファイルへの出力は UTF-8 に固定する（Windows の既定の文字コードでは日本語を書けない場合がある）
        if stream is not None and not stream.isatty() and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    if args.home:
        os.environ["SOUND_DAIRY_HOME"] = args.home
    if args.cmd == "bench":
        pass  # 計測用の音声の取得にネットワークを使う（通常の処理プロセスではない）
    elif args.cmd != "models" or args.download is None:
        from .engine import offline_mode

        offline_mode()
    try:
        return COMMANDS[args.cmd](args)
    except KeyboardInterrupt:
        return 130
    except (RuntimeError, ValueError, KeyError, FileNotFoundError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 2


def _engine(args, **kw):
    from .engine import Engine

    return Engine(load_settings(args), emit=ConsolePrinter(args.quiet), **kw)


def cmd_file(args) -> int:
    from .audio_io import UnsupportedAudio

    engine = _engine(args)
    try:
        try:
            info = engine.check_file(args.path)
        except UnsupportedAudio as e:
            print(f"エラー: {e}", file=sys.stderr)
            return 2
        if not args.quiet:
            from .output import fmt_pos

            s = engine.settings
            print(f"録音時間 {fmt_pos(info.duration)}　翻訳 {DIRECTION_LABELS[s.file_direction]}　"
                  f"区切り {s.interval_min}分　保存先 {s.records_path()}", file=sys.stderr)
        engine.check_models([engine.settings.file_direction])
        result_box = {}

        def run():
            result_box["r"] = engine.add_file(args.path, args.name, wait=True)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        try:
            while t.is_alive():
                t.join(0.2)
        except KeyboardInterrupt:
            print("\nキャンセルしています（確定分は保存します）…", file=sys.stderr)
            engine.cancel_file()
            t.join()
        r = result_box.get("r") or {}
        if r.get("message"):
            print(r["message"], file=sys.stderr)
        if r.get("utterances") and not args.no_wait_summary and not engine.summaries.held:
            print("要約を作成しています（本文は保存済み）…", file=sys.stderr)
            engine.summaries.wait_idle()
        print(r.get("folder", ""))
        return 0 if r.get("status") == "completed" else 1
    finally:
        engine.close()


def cmd_live(args) -> int:
    from .capture import CaptureThread
    from .live import MODE_LABELS, MODES

    engine = _engine(args)
    s = engine.settings
    session = None
    captures = {}
    try:
        print(f"入力モード: {MODE_LABELS[args.mode]}　区切り {s.interval_min}分", file=sys.stderr)
        if args.mode in ("pc", "both"):
            print("注意: PC再生音は出力機器単位で取得します（通知や別アプリの音も含まれます）。"
                  "マイクは会議アプリのミュートとは独立して動作します。", file=sys.stderr)
        if args.mode == "both":
            print("同時入力ではヘッドセットを推奨します（スピーカーの音がマイクに回り込むと二重に残ります）。",
                  file=sys.stderr)
        input("Enter で開始します（開始するまでマイクにはアクセスしません）")
        session = engine.start_live(args.mode, args.name)

        def on_audio(src, data, arrived=None):
            session.feed(src, data, arrived=arrived)

        def on_error(src, msg):
            session.input_lost(src, msg)

        def open_inputs():
            for src in MODES[args.mode]:
                dev = args.mic_device or s.mic_device if src == "mic" else args.pc_device or s.pc_device
                c = CaptureThread(src, dev, on_audio, on_error)
                captures[src] = c
                if session.lost[src]:
                    session.input_restored(src)
                c.start()
                print(f"・{'マイク' if src == 'mic' else 'PC音声'}: {c.name}", file=sys.stderr)

        def close_inputs():
            for c in captures.values():
                c.stop()
            captures.clear()

        open_inputs()
        print("操作: p=一時停止/再開  m=マイクのミュート切替  c=PC音声のミュート切替  q=停止", file=sys.stderr)
        while True:
            cmd = input().strip().lower()
            if cmd == "q":
                break
            if cmd == "p":
                if session.state == "listening":
                    session.pause()
                    close_inputs()  # 一時停止中は入力を解放する
                else:
                    close_inputs()
                    session.resume()
                    open_inputs()
            elif cmd in ("m", "c"):
                src = "mic" if cmd == "m" else "pc"
                if src in session.muted:
                    session.mute(src, not session.muted[src])
        close_inputs()
        info = engine.stop_live()
        print(f"保存先: {info['folder']}（確定 {info['utterances']} 件、区間 {info['sections']}、"
              f"翻訳未完了 {info['untranslated']} 件）", file=sys.stderr)
        if info["utterances"]:
            print("要約を作成しています…", file=sys.stderr)
            engine.summaries.wait_idle()
        return 0
    except (KeyboardInterrupt, EOFError):
        for c in captures.values():
            c.stop()
        if session and session.state != "stopped":
            engine.stop_live()
        return 0
    finally:
        engine.close()


def cmd_history(args) -> int:
    engine = _engine(args, start_summaries=False)
    for r in engine.store.records(args.search):
        print(f"{r.id[:8]}  {r.created_at}  {r.kind:4}  {r.status:11}  {r.name}")
    engine.close()
    return 0


def cmd_show(args) -> int:
    engine = _engine(args, start_summaries=False)
    r = engine.store.record(args.record)
    print(f"{r.name}（{r.kind}, {r.status}）\n保存先: {r.folder}")
    if r.message:
        print(r.message)
    for s in engine.store.sections(r.id):
        n = len(engine.store.utterances(r.id, s["idx"]))
        print(f"  区間 {s['idx']:02d}  {engine.writer.section_range(r, s['t_start'], s['t_end'])}  "
              f"発話 {n}  要約 {s['summary_status']}  {s['note'] or ''} {s['summary_error'] or ''}")
    engine.close()
    return 0


def cmd_export(args) -> int:
    engine = _engine(args, start_summaries=False)
    for p in engine.export(args.record):
        print(p)
    engine.close()
    return 0


def cmd_summarize(args) -> int:
    engine = _engine(args)
    n = engine.rerun_summary(args.record, args.section)
    print(f"{n} 区間の要約を再実行します", file=sys.stderr)
    engine.summaries.wait_idle()
    engine.close()
    return 0


def cmd_retranslate(args) -> int:
    engine = _engine(args, start_summaries=False)
    engine.retranslate(args.utterance, args.lang, args.text)
    engine.close()
    return 0


def cmd_delete(args) -> int:
    engine = _engine(args, start_summaries=False)
    files = engine.delete_preview(args.record)
    print("次の生成ファイルを削除します（入力元の録音ファイルは削除しません）:")
    for f in files:
        print(f"  {f}")
    if not args.yes and input("削除しますか？ [y/N] ").strip().lower() != "y":
        engine.close()
        return 1
    engine.delete(args.record)
    engine.close()
    return 0


def cmd_models(args) -> int:
    from .models import download, is_installed, model_path, model_specs

    s = Settings.load()
    specs = model_specs(s)
    if args.download is not None:
        from .models import m2m_spec

        keys = args.download or [m.key for m in specs]
        if "en-ja" in keys and s.mt_en_ja == "opus-mt-en-jap":
            specs = [m2m_spec() if m.key == "en-ja" else m for m in specs]
        for m in specs:
            if m.key in keys:
                download(s, m, log=lambda msg: print(msg, flush=True))
                print(f"完了: {m.key}", flush=True)
    print(f"モデルの保存先: {s.models_path()}")
    for m in specs:
        mark = "導入済み" if is_installed(s, m) else "未導入"
        print(f"  [{mark}] {m.key:8} {m.purpose:8} {m.size:18} 配布元 {m.repo}\n           → {model_path(s, m)}")
    return 0


def cmd_selftest(args) -> int:
    from .selftest import run

    return run(require_llama=args.require_llama, require_capture=args.require_capture, require_ja=args.require_ja)


def cmd_import_models(args) -> int:
    from .models import import_from

    done = import_from(Settings.load(), Path(args.path))
    print(f"導入しました: {', '.join(done) or 'なし'}")
    return 0 if done else 1


def cmd_devices(args) -> int:
    from .capture import list_devices

    d = list_devices()
    print("マイク:\n  " + "\n  ".join(d["mic"]))
    print("出力機器（PC再生音）:\n  " + "\n  ".join(d["pc"]))
    return 0


def cmd_config(args) -> int:
    from dataclasses import asdict
    import json

    s = Settings.load()
    for a in args.assign:
        k, _, v = a.partition("=")
        s.set_value(k.strip(), v.strip())
    if args.assign:
        print(f"保存しました: {s.save()}", file=sys.stderr)
    print(json.dumps(asdict(s), ensure_ascii=False, indent=2))
    return 0


def cmd_serve(args) -> int:
    from .engine import Engine, serve

    kw = {}
    if args.demo:
        from .demo import demo_factories

        kw = demo_factories()
    return serve(lambda emit: Engine(load_settings(args), emit=emit, **kw))


def cmd_bench(args) -> int:
    import platform

    from . import bench

    if args.fleurs:
        utts, dataset = bench.load_fleurs(args.fleurs, limit=args.limit), f"FLEURS {args.fleurs} test"
    elif args.folder:
        utts, dataset = bench.load_folder(Path(args.folder), args.limit), args.folder
    else:
        raise ValueError("--fleurs か --folder を指定してください")
    s = load_settings(args)
    meta = {"dataset": dataset, "machine": f"{platform.processor() or platform.machine()}、"
            f"{os.cpu_count()} スレッド、{platform.system()} {platform.release()}"}
    bench.run(args.engine, utts, s.models_path(), args.threads, meta,
              Path(args.json) if args.json else None, Path(args.markdown) if args.markdown else None,
              log=lambda m: print(m, flush=True))
    return 0


def cmd_web(args) -> int:
    from .engine import Engine
    from .web import run

    kw = {}
    if args.demo:
        from .demo import demo_factories

        kw = demo_factories()
    return run(lambda emit: Engine(load_settings(args), emit=emit, **kw), demo=args.demo, port=args.port,
               open_browser=not args.no_browser, window="tab" if args.tab else "app",
               log=lambda m: print(m, flush=True))


COMMANDS = {
    "file": cmd_file, "live": cmd_live, "history": cmd_history, "show": cmd_show, "export": cmd_export,
    "summarize": cmd_summarize, "retranslate": cmd_retranslate, "delete": cmd_delete,
    "models": cmd_models, "devices": cmd_devices, "selftest": cmd_selftest, "import-models": cmd_import_models, "config": cmd_config, "serve": cmd_serve,
    "web": cmd_web, "bench": cmd_bench,
}

if __name__ == "__main__":
    sys.exit(main())

"""コマンドラインエントリポイント。"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Iterable, List

from .writers import WRITERS, Segment

AUDIO_EXTS = {
    ".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".opus",
    ".wma", ".webm", ".mp4", ".mov", ".mkv",
}


def collect_inputs(paths: Iterable[str]) -> List[Path]:
    """ファイル・ディレクトリ指定から音声ファイル一覧を作る。"""
    files: List[Path] = []
    for p in map(Path, paths):
        if p.is_dir():
            files.extend(
                sorted(f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in AUDIO_EXTS)
            )
        elif p.is_file():
            files.append(p)
        else:
            print(f"警告: 見つかりません: {p}", file=sys.stderr)
    return files


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="sound-dairy",
        description="音声ファイルをローカルで文字起こしします (faster-whisper)。",
    )
    ap.add_argument("inputs", nargs="+", help="音声ファイルまたはディレクトリ")
    ap.add_argument("-m", "--model", default="small",
                    help="モデル名 (tiny/base/small/medium/large-v3/large-v3-turbo) "
                         "またはローカルのモデルディレクトリ。既定: small")
    ap.add_argument("-l", "--language", default=None,
                    help="言語コード (例: ja, en)。省略時は自動判定")
    ap.add_argument("-f", "--format", default="txt",
                    help=f"出力形式。カンマ区切りで複数可 ({','.join(WRITERS)}, all)。既定: txt")
    ap.add_argument("-o", "--output-dir", default=None,
                    help="出力先ディレクトリ。省略時は音声ファイルと同じ場所")
    ap.add_argument("--device", default="auto", choices=["auto", "cpu", "cuda"],
                    help="推論デバイス。既定: auto")
    ap.add_argument("--compute-type", default="default",
                    help="量子化タイプ (int8, float16, int8_float16 など)。既定: default")
    ap.add_argument("--beam-size", type=int, default=5, help="ビームサイズ。既定: 5")
    ap.add_argument("--no-vad", action="store_true",
                    help="VAD (無音区間の除去) を無効にする")
    ap.add_argument("--initial-prompt", default=None,
                    help="固有名詞や文体のヒントとして与えるテキスト")
    ap.add_argument("--model-dir", default=None,
                    help="モデルのダウンロード/キャッシュ先")
    ap.add_argument("--local-only", action="store_true",
                    help="ネットワークに一切接続せず、キャッシュ済みモデルのみ使う")
    ap.add_argument("--overwrite", action="store_true",
                    help="既存の出力ファイルを上書きする")
    ap.add_argument("-q", "--quiet", action="store_true", help="進捗表示を抑制する")
    return ap


def parse_formats(spec: str) -> List[str]:
    fmts = [f.strip().lower() for f in spec.split(",") if f.strip()]
    if "all" in fmts:
        return list(WRITERS)
    bad = [f for f in fmts if f not in WRITERS]
    if bad:
        raise SystemExit(f"未対応の出力形式: {', '.join(bad)}")
    return fmts


def main(argv: List[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    formats = parse_formats(args.format)
    files = collect_inputs(args.inputs)
    if not files:
        print("文字起こし対象のファイルがありません。", file=sys.stderr)
        return 1

    out_dir = Path(args.output_dir) if args.output_dir else None
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)

    def outputs_for(f: Path) -> dict:
        base = (out_dir or f.parent) / f.stem
        return {fmt: base.with_suffix(f".{fmt}") for fmt in formats}

    todo = []
    for f in files:
        outs = outputs_for(f)
        if not args.overwrite and all(p.exists() for p in outs.values()):
            if not args.quiet:
                print(f"スキップ (出力済み): {f}", file=sys.stderr)
            continue
        todo.append((f, outs))
    if not todo:
        return 0

    # 重い import はここで行う (--help を速くするため)
    from faster_whisper import WhisperModel

    if not args.quiet:
        print(f"モデル読み込み中: {args.model} ({args.device})", file=sys.stderr)
    try:
        model = WhisperModel(
            args.model,
            device=args.device,
            compute_type=args.compute_type,
            download_root=args.model_dir,
            local_files_only=args.local_only,
        )
    except Exception as e:  # noqa: BLE001
        print(
            f"エラー: モデル '{args.model}' を読み込めませんでした: {e}\n"
            "初回はモデルのダウンロード (huggingface.co) にネットワーク接続が必要です。"
            "オフライン環境では事前にダウンロードしたモデルのディレクトリを -m に指定してください。",
            file=sys.stderr,
        )
        return 2

    failed = 0
    for f, outs in todo:
        if not args.quiet:
            print(f"\n▶ {f}", file=sys.stderr)
        t0 = time.time()
        try:
            seg_iter, info = model.transcribe(
                str(f),
                language=args.language,
                beam_size=args.beam_size,
                vad_filter=not args.no_vad,
                initial_prompt=args.initial_prompt,
            )
            segments: List[Segment] = []
            for s in seg_iter:
                segments.append(Segment(start=s.start, end=s.end, text=s.text))
                if not args.quiet:
                    pct = min(100.0, s.end / info.duration * 100) if info.duration else 0
                    print(f"  [{pct:5.1f}%] {s.text.strip()}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            print(f"エラー: {f}: {e}", file=sys.stderr)
            failed += 1
            continue

        meta = {
            "source": str(f),
            "model": args.model,
            "language": info.language,
            "language_probability": round(info.language_probability, 4),
            "duration": round(info.duration, 3),
        }
        for fmt, path in outs.items():
            path.write_text(WRITERS[fmt](segments, meta), encoding="utf-8")
            if not args.quiet:
                print(f"  → {path}", file=sys.stderr)
        if not args.quiet:
            el = time.time() - t0
            print(f"  完了: 言語={info.language} 長さ={info.duration:.1f}s 処理={el:.1f}s",
                  file=sys.stderr)

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

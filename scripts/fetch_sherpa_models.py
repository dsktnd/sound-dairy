"""計測用: sherpa-onnx の公式モデル一覧（GitHub リリース asr-models）から日本語の候補を取ってくる。

使い方: python scripts/fetch_sherpa_models.py <保存先> [<名前の一部> ...]
見つかったモデルのフォルダーを 1 行ずつ標準出力に書く。
"""

import json
import os
import re
import sys
import tarfile
import urllib.request
from pathlib import Path

API = "https://api.github.com/repos/k2-fsa/sherpa-onnx/releases/tags/asr-models"
# 名前の一部 → いちばん良さそうな 1 つを選ぶ（int8 を優先、新しい日付を優先）
DEFAULT = ["zipformer-ja-reazonspeech", "parakeet-tdt_ctc-0.6b-ja", "haas-ja", "qwen3-asr-0.6b", "cohere-transcribe"]


def assets():
    req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", f"Bearer {tok}")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)["assets"]


def pick(names, key):
    cands = [n for n in names if key.lower() in n.lower() and n.endswith(".tar.bz2")]
    cands.sort(key=lambda n: ("int8" in n.lower(), re.findall(r"\d{4}-\d{2}-\d{2}", n), -len(n)), reverse=True)
    return cands[0] if cands else None


def main():
    dest = Path(sys.argv[1])
    dest.mkdir(parents=True, exist_ok=True)
    keys = sys.argv[2:] or DEFAULT
    al = assets()
    by_name = {a["name"]: a for a in al}
    print("ja/多言語らしいモデル:", *[n for n in by_name if re.search(r"ja|reazon|qwen3|cohere|haas", n, re.I)],
          sep="\n  ", file=sys.stderr)
    for key in keys:
        name = pick(by_name, key)
        if not name:
            print(f"見つかりません: {key}", file=sys.stderr)
            continue
        a = by_name[name]
        print(f"取得: {name}（{a['size'] / 1e6:.0f} MB）", file=sys.stderr)
        arc = dest / name
        urllib.request.urlretrieve(a["browser_download_url"], arc)
        with tarfile.open(arc) as t:
            t.extractall(dest, filter="data")
        arc.unlink()
        folder = dest / name[: -len(".tar.bz2")]
        if not folder.is_dir():  # アーカイブ内のフォルダー名が違う場合
            folder = max((p for p in dest.iterdir() if p.is_dir()), key=lambda p: p.stat().st_mtime)
        print(folder)


if __name__ == "__main__":
    main()

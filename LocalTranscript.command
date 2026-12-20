#!/bin/zsh
# macOS 開発環境用。Web サーバーを開き、音声は「記録を開始」を押してから取得する。
cd -- "${0:A:h}" || exit 1
if [[ ! -x .venv/bin/sound-dairy ]]; then
  print -u2 '先に README.md の開発用手順で .venv を作成してください。'
  exit 1
fi
exec .venv/bin/sound-dairy web --tab "$@"

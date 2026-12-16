"""sound-dairy: 端末内で完結する日英の文字起こし・翻訳・要約エンジン"""

try:
    from importlib.metadata import PackageNotFoundError, version

    __version__ = version("sound-dairy")
except PackageNotFoundError:  # 未インストールのまま動かしたとき
    __version__ = "0.0.0"

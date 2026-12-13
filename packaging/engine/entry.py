"""同梱版（PyInstaller）の入口。画面アプリは `sound-dairy-engine.exe serve` で起動する。"""

import multiprocessing
import sys

from sound_dairy.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())

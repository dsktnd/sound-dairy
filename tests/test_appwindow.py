import json
import threading

from sound_dairy.appwindow import HANDOFF_SEC, AppWindow, app_command


class FakeProc:
    def __init__(self, code=0):
        self.code = code
        self.done = threading.Event()
        self.terminated = False

    def wait(self, timeout=None):
        import subprocess

        if timeout is None:
            self.done.wait()
            return self.code
        if not self.done.wait(timeout):
            raise subprocess.TimeoutExpired("x", timeout)
        return self.code

    def terminate(self):
        self.terminated = True
        self.done.set()


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def _window(tmp_path, proc, clock, closed):
    calls = []

    def popen(cmd, **kw):
        calls.append(cmd)
        return proc

    w = AppWindow("http://127.0.0.1:1/#token=x", tmp_path / "browser", lambda: closed.set(),
                  browser=tmp_path / "msedge.exe", popen=popen, clock=clock)
    return w, calls


def test_app_command_uses_dedicated_profile(tmp_path):
    cmd = app_command(tmp_path / "msedge.exe", "http://127.0.0.1:1/", tmp_path / "p", first_run=True)
    assert "--app=http://127.0.0.1:1/" in cmd
    assert f"--user-data-dir={tmp_path / 'p'}" in cmd
    assert any(c.startswith("--window-size=") for c in cmd)
    assert not any(c.startswith("--window-size=")
                   for c in app_command(tmp_path / "e", "u", tmp_path / "p", first_run=False))


def test_closing_the_window_quits(tmp_path):
    proc, clock, closed = FakeProc(), Clock(), threading.Event()
    w, calls = _window(tmp_path, proc, clock, closed)
    assert w.open()
    state = json.loads((tmp_path / "browser" / "Local State").read_text(encoding="utf-8"))
    assert state["background_mode"]["enabled"] is False
    clock.t = HANDOFF_SEC + 10
    proc.done.set()
    assert closed.wait(2)
    # 2 回目はウインドウの大きさを指定しない（前回の大きさを使う）
    proc2 = FakeProc()
    w2, calls2 = _window(tmp_path, proc2, Clock(), threading.Event())
    w2.open()
    w2.close(wait=0)
    assert not any(c.startswith("--window-size=") for c in calls2[0])


def test_quick_exit_is_a_handoff_not_a_close(tmp_path):
    proc, clock, closed = FakeProc(), Clock(), threading.Event()
    w, _ = _window(tmp_path, proc, clock, closed)
    w.open()
    clock.t = 1.0
    proc.done.set()
    assert not closed.wait(0.3)


def test_engine_quit_closes_a_window_left_open(tmp_path):
    proc, clock, closed = FakeProc(), Clock(), threading.Event()
    w, _ = _window(tmp_path, proc, clock, closed)
    w.open()
    w.close(wait=0.1)
    assert proc.terminated
    assert not closed.wait(0.3)


def test_no_browser_found_falls_back(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALTRANSCRIPT_BROWSER", str(tmp_path / "missing.exe"))
    w = AppWindow("u", tmp_path / "b", lambda: None)
    assert w.open() is False

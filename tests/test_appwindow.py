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


class Fast(AppWindow):
    CONNECT_SEC = 0.3
    GONE_SEC = 0.2


def _fast(tmp_path, proc, clients, busy=lambda: False):
    closed, fell = threading.Event(), threading.Event()
    w = Fast("u", tmp_path / "b", closed.set, browser=tmp_path / "msedge.exe", popen=lambda c, **k: proc,
             clients=clients, busy=busy, fallback=fell.set, tick=0.01)
    return w, closed, fell


def test_handoff_then_window_closed_is_seen_by_the_connection(tmp_path):
    # 起動したプロセスはすぐ終わる（別のプロセスへ引き渡し）。画面がつながり、その後切れたら閉じたとみなす
    n = [0]
    proc = FakeProc()
    proc.done.set()
    w, closed, fell = _fast(tmp_path, proc, lambda: n[0])
    assert w.open()
    import time

    time.sleep(0.1)
    n[0] = 1
    time.sleep(0.4)
    assert not closed.is_set() and not fell.is_set()
    n[0] = 0
    assert closed.wait(2)
    assert not fell.is_set()


def test_never_connected_falls_back_to_default_browser(tmp_path):
    proc = FakeProc(code=21)
    proc.done.set()
    w, closed, fell = _fast(tmp_path, proc, lambda: 0)
    w.open()
    assert fell.wait(2)
    assert not closed.wait(0.3)


def test_busy_engine_is_not_quit_when_the_connection_drops(tmp_path):
    n, busy = [1], [True]
    w, closed, _ = _fast(tmp_path, FakeProc(), lambda: n[0], busy=lambda: busy[0])
    w.open()
    import time

    time.sleep(0.1)
    n[0] = 0
    assert not closed.wait(0.5)
    busy[0] = False
    assert closed.wait(2)
    w.close(wait=0)

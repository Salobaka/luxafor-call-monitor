"""Hardware-free checks for the monitor logic. Run: python3 test_monitor.py"""

import contextlib
import io
import re
import sys
import time
import types
from datetime import datetime, timedelta

import luxafor_call_monitor as m


class FakeLux:
    def __init__(self):
        self.colors = []

    def set_color(self, *rgb):
        self.colors.append(rgb)


class FakeIdle:
    def __init__(self, idle=0, locked=False):
        self.idle, self.locked = idle, locked

    def get_idle_time_seconds(self):
        return self.idle

    def is_screen_locked(self):
        return self.locked


class FakeCalls:
    def __init__(self, result):
        self.result = result

    def is_on_call(self):
        return self.result


class FakeLogger:
    def __init__(self):
        self.entries = []

    def append(self, state, message, when=None):
        self.entries.append((when, state, message))


def make_monitor(call=(False, None), idle=0, locked=False):
    return m.StatusMonitor(FakeLux(), FakeCalls(call), FakeIdle(idle, locked), FakeLogger())


def test_idle_thresholds():
    mon = make_monitor()
    for idle, state in [(m.ACTIVE_THRESHOLD, "AWAY"), (m.IDLE_THRESHOLD, "IDLE"),
                        (m.OFF_THRESHOLD, "OFF"), (0, "ACTIVE")]:
        mon._handle_idle(idle, False)
        assert mon.state == state, (idle, mon.state)
    mon._handle_idle(0, True)
    assert mon.state == "OFF"


def test_mic_call_overridden_by_lock():
    with contextlib.redirect_stdout(io.StringIO()):
        mon = make_monitor(call=(True, "Kumospace (Desktop App)"), locked=True)
        mon.tick()
        assert mon.state == "OFF", mon.state
        mon.idle_detector.locked = False
        mon.tick()
        assert mon.state == "OFF", "idle/lock is re-read every IDLE_CHECK_INTERVAL"
        mon.last_idle_check = 0
        mon.tick()
        assert mon.state == "CALL", mon.state
        # Lock never overrides a real call
        mon = make_monitor(call=(True, "Zoom (Desktop App)"), locked=True)
        mon.tick()
        assert mon.state == "CALL", mon.state


def test_mic_call_ends_when_idle():
    with contextlib.redirect_stdout(io.StringIO()):
        mon = make_monitor(call=(True, "Kumospace (Desktop App)"), idle=m.IDLE_THRESHOLD)
        mon.tick()
        assert mon.state == "IDLE", mon.state
        # Firefox mic is a real meeting: no idle override
        mon = make_monitor(call=(True, "Firefox (Desktop App)"), idle=m.IDLE_THRESHOLD)
        mon.tick()
        assert mon.state == "CALL", mon.state


def test_call_survives_one_missed_check():
    with contextlib.redirect_stdout(io.StringIO()):
        mon = make_monitor(call=(True, "Zoom (Desktop App)"))
        mon.tick()
        mon.call_detector.result = (False, None)
        mon.tick()
        assert mon.state == "CALL", mon.state
        mon.tick()
        assert mon.state == "ACTIVE", mon.state


def test_platform_switch_mid_call():
    with contextlib.redirect_stdout(io.StringIO()):
        mon = make_monitor(call=(True, "Zoom (Desktop App)"))
        mon.tick()
        mon.call_detector.result = (True, "Kumospace (Desktop App)")
        mon.tick()
        assert mon.current_platform == "Kumospace (Desktop App)"
        assert len(mon.luxafor.colors) == 1  # no new call started


def test_sleep_is_logged_as_stop():
    mon = make_monitor(call=(True, "Zoom (Desktop App)"))
    with contextlib.redirect_stdout(io.StringIO()):
        mon.tick()
        asleep_at = mon.last_tick = time.time() - 3600
        mon.tick()
        mon.call_detector.result = (False, None)
        mon.last_tick = time.time() - 3600
        mon.tick()
    states = [(state, msg) for _, state, msg in mon.logger.entries]
    assert states == [("CALL", "On call on Zoom (Desktop App)"), ("STOP", "Mac asleep"),
                      ("CALL", "On call on Zoom (Desktop App)"), ("STOP", "Mac asleep"),
                      ("ACTIVE", "Active")], states
    assert mon.logger.entries[1][0] == datetime.fromtimestamp(asleep_at)
    mon.last_tick = time.time() - 3600
    mon.idle_detector.idle = m.ACTIVE_THRESHOLD
    with contextlib.redirect_stdout(io.StringIO()):
        mon.tick()
    assert mon.state == "AWAY", mon.state


def test_instance_pattern():
    for cmd, hit in [
            ("/opt/homebrew/bin/python3 /x/luxafor_call_monitor.py --debug", True),
            ("/opt/homebrew/.../Python luxafor_call_monitor.py", True),
            ("python3 -m pylint luxafor_call_monitor.py", False),
            ("python3 -c import luxafor_call_monitor.py", False),
            ("python3 test_monitor.py", False)]:
        assert bool(re.search(m.INSTANCE_PATTERN, cmd)) == hit, cmd


def test_stop_other_instances():
    alive, kills, clock = {101, 102, 103}, [], [0.0]

    def fake_kill(pid, sig):
        kills.append((pid, sig))
        if pid == 102 or sig == m.signal.SIGKILL and pid != 104:
            alive.discard(pid)

    fakes = {"_launchd_agent_pid": lambda: 101, "_pid_alive": lambda pid: pid in alive,
             "_bootout_launchd_agent": lambda: alive.discard(101) or True,
             "time": types.SimpleNamespace(time=lambda: clock[0],
                                           sleep=lambda s: clock.__setitem__(0, clock[0] + s))}
    real = {name: getattr(m, name) for name in fakes}
    real_kill, m.os.kill = m.os.kill, fake_kill
    vars(m).update(fakes)
    try:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            assert m._stop_other_instances(["101", "102", "103"]) is True, out.getvalue()
            assert kills == [(102, m.signal.SIGTERM), (103, m.signal.SIGTERM),
                             (103, m.signal.SIGKILL)], kills  # agent booted out, not killed
            alive.add(104)
            assert m._stop_other_instances(["104"]) is False
        assert "PID 104 is still running" in out.getvalue(), out.getvalue()
    finally:
        m.os.kill = real_kill
        vars(m).update(real)


def test_day_summary_ignores_stop():
    day = datetime(2026, 12, 1)
    entries = [(day.replace(hour=9), "ACTIVE", "Active"),
               (day.replace(hour=10), "CALL", "On call"),
               (day.replace(hour=11), "ACTIVE", "Active"),
               (day.replace(hour=12), "STOP", "Stopped")]
    summary = m._day_summary(entries, day.date(), day + timedelta(days=5))
    assert summary == "📊 2026-12-01: 1 call (1h 0m) · Active 2h 0m", summary


def test_day_summary_carries_state_past_midnight():
    day = datetime(2026, 12, 2)
    entries = [(day.replace(hour=1), "ACTIVE", "Active"),
               (day.replace(hour=2), "STOP", "Stopped")]
    summary = m._day_summary(entries, day.date(), day + timedelta(days=5), "CALL")
    assert summary == "📊 2026-12-02: 1 call (1h 0m) · Active 1h 0m", summary
    summary = m._day_summary(entries, day.date(), day + timedelta(days=5), "STOP")
    assert summary == "📊 2026-12-02: Active 1h 0m", summary


def test_render_history_last_7_days():
    now = datetime.now()
    entries = [(now - timedelta(days=30), "ACTIVE", "old"),
               (now - timedelta(days=1), "ACTIVE", "recent")]
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        m.render_history(entries)
    assert "recent" in out.getvalue() and "old" not in out.getvalue()


def test_browser_url_match():
    det = m.CallDetector()
    det._ps_cache = "/Applications/Safari.app/Contents/MacOS/Safari\n"
    det._ps_cache_time = float("inf")
    real_mic = m._mic_input_bundle_ids
    m._mic_input_bundle_ids = lambda: {"com.apple.WebKit.GPU"}
    try:
        _check_browser_urls(det)
    finally:
        m._mic_input_bundle_ids = real_mic
    det._ps_cache = ("/Cryptexes/App/System/Applications/Safari.app/Contents/Extensions/"
                     "SafariLinkExtension.appex/Contents/MacOS/SafariLinkExtension\n")
    assert not det._is_app_running("Safari"), "helper alone is not Safari running"


def test_kumospace_needs_camera():
    det = m.CallDetector()
    det._ps_cache = ("/Applications/Kumospace.app/Contents/MacOS/Kumospace\n"
                     "/Applications/Firefox.app/Contents/MacOS/firefox\n")
    det._ps_cache_time = float("inf")
    det._check_desktop_apps = lambda: None
    det._check_browser_tabs = lambda: (False, None)
    real_mic, real_cam = m._mic_input_bundle_ids, m._camera_in_use
    try:
        m._mic_input_bundle_ids = lambda: {"com.electron.kumospace.helper"}
        for camera, expected in ((False, (False, None)),
                                 (True, (True, "Kumospace (Desktop App)")),
                                 (None, (True, "Kumospace (Desktop App)"))):
            m._camera_in_use = lambda camera=camera: camera
            assert det.is_on_call() == expected, (camera, "focus mode = mic, no camera")
        m._mic_input_bundle_ids = lambda: {"org.mozilla.firefox"}
        m._camera_in_use = lambda: False
        assert det.is_on_call() == (True, "Firefox (Desktop App)"), "Firefox stays mic only"
    finally:
        m._mic_input_bundle_ids, m._camera_in_use = real_mic, real_cam


def _check_browser_urls(det):
    det._run_script = lambda script, timeout=3: (
        "https://mail.google.com/, https://meet.google.com/abc-defg-hij")
    assert det._check_browser_tabs() == (True, "Safari (Google Meet)")
    m._mic_input_bundle_ids = lambda: {"com.electron.kumospace.helper"}
    assert det._check_browser_tabs() == (False, None), "tab left open, mic idle"
    m._mic_input_bundle_ids = lambda: None
    assert det._check_browser_tabs() == (True, "Safari (Google Meet)"), "scan failed"
    for idle_tab in ("https://teams.microsoft.com/v2/", "https://teams.cloud.microsoft/",
                     "https://us02web.zoom.us/j/123?pwd=x"):
        det._run_script = lambda script, timeout=3, url=idle_tab: url
        assert det._check_browser_tabs() == (False, None), idle_tab
    det._run_script = lambda script, timeout=3: "https://app.zoom.us/wc/123/join"
    assert det._check_browser_tabs() == (True, "Safari (Zoom)")
    det._run_script = lambda script, timeout=3: "NO"
    assert det._check_browser_tabs() == (False, None)


class FakeHidDevice:
    def __init__(self, plugged, writes):
        self.plugged, self.writes = plugged, writes

    def open(self, *_ids):
        if not self.plugged[0]:
            raise OSError("not found")

    def write(self, payload):
        self.writes.append(payload)
        return len(payload)

    def close(self):
        pass


def test_replugged_light_gets_current_color():
    plugged, writes = [False], []
    fake_hid = types.SimpleNamespace(device=lambda: FakeHidDevice(plugged, writes))
    real_hid = sys.modules.get("hid")
    sys.modules["hid"] = fake_hid
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            lux = m.LuxaforController(brightness=100, fatal=False)  # no device: keeps running
            mon = m.StatusMonitor(lux, FakeCalls((False, None)), FakeIdle(), FakeLogger())
            mon.tick()
            plugged[0] = True
            mon.last_refresh = lux._last_reconnect_attempt = 0
            mon.tick()
    finally:
        sys.modules.pop("hid")
        if real_hid:
            sys.modules["hid"] = real_hid
    assert out.getvalue().count("WARN") == 1, out.getvalue()
    assert writes == [[0, 1, 0xFF, 255, 255, 0, 0, 0]], writes


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")

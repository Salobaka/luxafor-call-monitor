#!/usr/bin/env python3
"""
Luxafor Call Monitor for macOS
Startup brightness prompt (15s window); last choice saved for next run.
Run with --help for options.

Interactive sessions ask for LED brightness (0-100) on startup with a
15-second window: Enter accepts the default and the choice is saved to
~/.luxafor_brightness for the next run. Non-interactive starts (launchd
agent, pipes) never prompt — brightness is flag > saved > 75.

Status transitions are persisted to ~/.luxafor_status_history.log and the
last 7 days are replayed with per-day summaries on startup in interactive
sessions.
"""

import subprocess
import time
import sys
import os
import argparse
import signal
import select
import ctypes
import ctypes.util
from datetime import datetime, timedelta

# Hardware
LUXAFOR_VENDOR_ID = 0x04d8
LUXAFOR_PRODUCT_ID = 0xf372

# Timing (seconds)
ACTIVE_THRESHOLD = 5 * 60
IDLE_THRESHOLD = 30 * 60
OFF_THRESHOLD = 60 * 60
MIN_CALL_DURATION = 60
CALL_END_MISSES = 2  # consecutive no-call checks before a call ends
CALL_CHECK_INTERVAL = 3
IDLE_CHECK_INTERVAL = 30
SLEEP_GAP = 60  # a longer pause between checks means the Mac was asleep

EXIT_NO_DEVICE_FOUND = 3
RECONNECT_INTERVAL = 30

# UI
TEAMS_MIN_WINDOW_WIDTH = 800
TEAMS_MIN_WINDOW_HEIGHT = 600

# Persistence
HISTORY_LOG_PATH = os.path.expanduser("~/.luxafor_status_history.log")
HISTORY_REPLAY_DAYS = 7
BRIGHTNESS_SAVE_PATH = os.path.expanduser("~/.luxafor_brightness")
DEFAULT_BRIGHTNESS = 75
BRIGHTNESS_PROMPT_TIMEOUT = 15

# launchd agent that auto-starts this monitor
LAUNCHD_AGENT_LABEL = "com.luxafor.callmonitor"
LAUNCHD_AGENT_PLIST_PATH = "~/Library/LaunchAgents/com.luxafor.callmonitor.plist"

# Status states, display emoji, and LED colors (RGB)
STATE_EMOJI = {
    "CALL": "🔴",
    "ACTIVE": "🟡",
    "AWAY": "🟢",
    "IDLE": "🔵",
    "OFF": "⚫",
    "STOP": "⚫",
}
STATE_COLORS = {
    "CALL": (255, 0, 0),
    "ACTIVE": (255, 255, 0),
    "AWAY": (0, 255, 0),
    "IDLE": (0, 0, 255),
    "OFF": (0, 0, 0),
}

# Browser meeting URL fragments → display name. Each service may list
# multiple URL fragments; a tab matching any fragment counts as a call.
# Teams and Zoom match meeting-specific fragments, never a bare host, so
# all-day background tabs (Teams chat at teams.cloud.microsoft, the Zoom
# /j/ launcher page left open after the app takes over) stay non-calls.
MEETING_URL_PATTERNS = {
    "MEET": (("meet.google.com",), "Google Meet"),
    "TEAMS": (("meetup-join", "teams.live.com/meet"), "Teams"),
    "ZOOM": (("zoom.us/wc/",), "Zoom"),
    "SLACK": (("slack.com/huddle",), "Slack"),
}

# Apps whose window titles don't reveal a call; detected instead by the app
# actively capturing the microphone. Bundle-ID fragment → display name
# (display name must equal the .app name; it gates the scan via `ps`).
MIC_APPS = {
    "kumospace": "Kumospace",
    "org.mozilla.firefox": "Firefox",  # no AppleScript tab URLs, so mic only
}
# Virtual-office apps keep the mic open while you sit in the space (focus mode
# too), so these need a camera on as well, and a locked screen or
# IDLE_THRESHOLD of no input overrides them (not Firefox: its mic means a real
# meeting).
MIC_PLATFORMS = {"Kumospace (Desktop App)"}

VERSION = "8.5"

BANNER = f"""\
============================================================
Luxafor Call Monitor - VERSION {VERSION}
============================================================
Status Colors:
  🔴 RED    - On a call (DO NOT DISTURB)
  🟡 YELLOW - Active at computer
  🟢 GREEN  - Stepped away (5-30 min inactive)
  🔵 BLUE   - Idle/Away (30+ min inactive)
  ⚫ OFF    - Long idle (60+ min inactive)

Press Ctrl+C to stop
History: ~/.luxafor_status_history.log
============================================================
"""


DEBUG = False


def _debug(message):
    """Print a debug line when --debug is on."""
    if DEBUG:
        print(f"  [DEBUG] {message}")


def _timestamp():
    """Current time as HH:MM:SS."""
    return datetime.now().strftime('%H:%M:%S')


def _format_duration(seconds):
    """Format seconds to human-readable duration string."""
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    if hours > 0:
        return f"{hours}h {minutes}m"
    if minutes > 0:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


class _AudioAddress(ctypes.Structure):
    """CoreAudio AudioObjectPropertyAddress."""
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32),
                ("element", ctypes.c_uint32)]


def _fourcc(code):
    """Four-char code ('prs#') as the uint32 CoreAudio expects."""
    return int.from_bytes(code.encode(), "big")


def _mic_input_bundle_ids():
    """Bundle IDs of processes currently capturing audio input (macOS 14+).

    Returns None when CoreAudio is unavailable or the query fails.
    """
    try:
        core_audio = ctypes.CDLL(ctypes.util.find_library("CoreAudio"))
        core_fn = ctypes.CDLL(ctypes.util.find_library("CoreFoundation"))
        core_fn.CFStringGetCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        core_fn.CFRelease.argtypes = [ctypes.c_void_p]
    except (OSError, TypeError):
        return None

    def get(obj, selector, ctype, count):
        addr = _AudioAddress(_fourcc(selector), _fourcc("glob"), 0)
        buf = (ctype * count)()
        size = ctypes.c_uint32(ctypes.sizeof(buf))
        err = core_audio.AudioObjectGetPropertyData(
            obj, ctypes.byref(addr), 0, None, ctypes.byref(size), buf)
        return [] if err else list(buf)[:size.value // ctypes.sizeof(ctype)]

    addr = _AudioAddress(_fourcc("prs#"), _fourcc("glob"), 0)
    size = ctypes.c_uint32(0)
    if core_audio.AudioObjectGetPropertyDataSize(
            1, ctypes.byref(addr), 0, None, ctypes.byref(size)):
        return None

    bundle_ids = set()
    for proc in get(1, "prs#", ctypes.c_uint32, size.value // 4):
        if get(proc, "piri", ctypes.c_uint32, 1) != [1]:
            continue
        cf_str = get(proc, "pbid", ctypes.c_void_p, 1)
        if cf_str and cf_str[0]:
            buf = ctypes.create_string_buffer(256)
            core_fn.CFStringGetCString(cf_str[0], buf, 256, 0x08000100)  # UTF-8
            core_fn.CFRelease(cf_str[0])
            bundle_ids.add(buf.value.decode())
    return bundle_ids


def _camera_in_use():
    """True if any camera is streaming to some app; None when the query fails."""
    try:
        get_data = ctypes.CDLL(
            ctypes.util.find_library("CoreMediaIO")).CMIOObjectGetPropertyData
    except (OSError, TypeError, AttributeError):
        return None

    def get(obj, selector, count):
        addr = _AudioAddress(_fourcc(selector), _fourcc("glob"), 0)
        buf = (ctypes.c_uint32 * count)()
        used = ctypes.c_uint32(0)
        err = get_data(obj, ctypes.byref(addr), 0, None, ctypes.sizeof(buf),
                       ctypes.byref(used), buf)
        return None if err else list(buf)[:used.value // 4]

    devices = get(1, "dev#", 64)  # 1 = system object; 'gone' = running somewhere
    return None if devices is None else any(get(d, "gone", 1) == [1] for d in devices)


def _uses_mic(bundle_ids, fragment):
    """True if any mic-capturing bundle ID contains the lowercase fragment."""
    return any(fragment in bundle_id.lower() for bundle_id in bundle_ids)


# ── Luxafor USB Controller ──────────────────────────────────


class LuxaforController:
    """Controls Luxafor USB device using hidapi."""

    def __init__(self, brightness=75, fatal=True):
        self.device = None
        self.brightness = max(0, min(100, brightness))
        self._last_reconnect_attempt = time.time()
        self._warned = False
        try:
            import hid
        except ImportError:
            print("ERROR: hidapi not installed. Run: pip install hidapi")
            sys.exit(1)
        self.hid = hid
        self.connect(fatal=fatal)

    def connect(self, fatal=True):
        """Connect to Luxafor device; non-fatal failures warn once until reconnected."""
        try:
            self.device = self.hid.device()
            self.device.open(LUXAFOR_VENDOR_ID, LUXAFOR_PRODUCT_ID)
            print("✓ Connected to Luxafor device", flush=True)
            self._warned = False
        except Exception as e:
            self.device = None
            if not fatal:
                if not self._warned:
                    print(f"WARN: Luxafor not connected ({e}) — retrying every "
                          f"{RECONNECT_INTERVAL}s", flush=True)
                    self._warned = True
                return
            print(f"ERROR: no_device_found — could not connect to Luxafor "
                  f"(vendor={LUXAFOR_VENDOR_ID:#06x}, product={LUXAFOR_PRODUCT_ID:#06x}): {e}",
                  flush=True)
            others = _other_running_instances()
            if others:
                print(f"  Another instance (PID {'/'.join(others)}) is already running "
                      "and holds the device — macOS allows only one process to open "
                      "the Luxafor at a time.", flush=True)
                print("  Another instance may have started at the same time — "
                      "rerun to take over.", flush=True)
            else:
                print("  Make sure your Luxafor is plugged in via USB", flush=True)
            sys.exit(EXIT_NO_DEVICE_FOUND)

    def _apply_brightness(self, value):
        """Scale a 0-255 colour value by the brightness percentage."""
        return int(value * self.brightness / 100)

    def set_color(self, red, green, blue):
        """Set Luxafor color with brightness adjustment. Reconnects on failure."""
        if not self.device:
            if time.time() - self._last_reconnect_attempt >= RECONNECT_INTERVAL:
                self._last_reconnect_attempt = time.time()
                self.connect(fatal=False)
            if not self.device:
                return
        red = self._apply_brightness(red)
        green = self._apply_brightness(green)
        blue = self._apply_brightness(blue)
        payload = [0, 1, 0xFF, red, green, blue, 0, 0]  # 0xFF = all LEDs
        try:
            result = self.device.write(payload)
            if result == -1:
                raise OSError("write returned -1")
        except Exception:
            # Device lost after long idle — reconnect and retry once
            try:
                self.device.close()
            except Exception:
                pass
            self.device = None
            self.connect(fatal=False)
            if not self.device:
                return
            try:
                self.device.write(payload)
            except Exception:
                self.device = None

    def close(self):
        """Close connection to Luxafor device."""
        if self.device:
            self.device.close()


# ── Idle Detector ────────────────────────────────────────────


class IdleDetector:
    """Detects user idle time on macOS."""

    def get_idle_time_seconds(self):
        """Get idle time in seconds from the HID idle timer."""
        try:
            result = subprocess.run(
                ['ioreg', '-c', 'IOHIDSystem'],
                capture_output=True, text=True, timeout=2,
            )
            for line in result.stdout.split('\n'):
                if 'HIDIdleTime' in line:
                    idle_seconds = int(line.split('=')[1].strip()) / 1_000_000_000
                    _debug(f"Idle time: {int(idle_seconds // 60)}m {int(idle_seconds % 60)}s")
                    return idle_seconds
        except Exception as e:
            _debug(f"Idle check error: {e}")

        return 0

    def is_screen_locked(self):
        """Check if the login session is locked (key only present while locked)."""
        try:
            result = subprocess.run(
                ['ioreg', '-n', 'Root', '-d1'],
                capture_output=True, text=True, timeout=2,
            )
            is_locked = '"CGSSessionScreenIsLocked"=Yes' in result.stdout
            if is_locked:
                _debug("Screen is locked")
            return is_locked
        except Exception as e:
            _debug(f"Screen lock check error: {e}")
            return False


# ── Call Detector ────────────────────────────────────────────


def _call_title_script(process, min_windows=0):
    """AppleScript: YES if a window title contains "call" (any case) or the
    app has at least min_windows windows (0 disables the window count)."""
    count_rule = f'''
            if (count of windows of process "{process}") >= {min_windows} then
                return "YES"
            end if''' if min_windows else ""
    return f'''
    tell application "System Events"
        if exists (process "{process}") then
            repeat with windowName in (name of every window of process "{process}")
                if windowName contains "call" then
                    return "YES"
                end if
            end repeat{count_rule}
        end if
        return "NO"
    end tell
    '''


class CallDetector:  # pylint: disable=too-few-public-methods
    """Detects active calls on macOS using multiple methods.

    Uses a fast `ps` pre-filter to skip AppleScript calls for apps that
    aren't running, reducing subprocess overhead per tick.
    """

    # Browsers to check for meeting tabs → bundle-ID fragment of the process
    # that captures the mic (Chrome/Edge helpers, Safari's WebKit GPU process)
    BROWSERS = {
        "Google Chrome": "com.google.chrome",
        "Google Chrome Beta": "com.google.chrome",
        "Google Chrome Dev": "com.google.chrome",
        "Google Chrome Canary": "com.google.chrome",
        "Safari": "com.apple.webkit",
        "Microsoft Edge": "com.microsoft.edgemac",
        "Microsoft Edge Beta": "com.microsoft.edgemac",
        "Microsoft Edge Dev": "com.microsoft.edgemac",
    }

    def __init__(self):
        self._ps_cache = ""
        self._ps_cache_time = 0

        # Pre-built desktop app scripts: (app_key, script, platform_name)
        min_w = TEAMS_MIN_WINDOW_WIDTH
        min_h = TEAMS_MIN_WINDOW_HEIGHT
        self._desktop_checks = [
            ("Slack", '''
            tell application "System Events"
                if exists (process "Slack") then
                    set windowList to name of every window of process "Slack"
                    repeat with windowName in windowList
                        -- Slack 4.x: while connected to a call/huddle the main
                        -- window title gets " [Main] 🏠" (🔊/🔇 appear only while
                        -- audio is active, verified live 2026-11-11), so 🏠 is
                        -- the stable connected marker. No "Huddle" text match:
                        -- titles carry channel names like "huddle-notes".
                        if windowName contains "🏠" then
                            return "YES"
                        end if
                    end repeat
                end if
                return "NO"
            end tell
            ''', "Slack (Desktop App)"),

            ("zoom.us", '''
            tell application "System Events"
                if exists (process "zoom.us") then
                    set windowList to name of every window of process "zoom.us"
                    repeat with windowName in windowList
                        -- AppleScript "contains" ignores case
                        if windowName contains "Zoom Meeting" then return "YES"
                        if windowName contains "zoom share" or windowName contains "zoom floating video" then return "YES"
                        if windowName contains "Annotation" and windowName contains "Zoom" then return "YES"
                        if windowName starts with "Zoom" and windowName contains "(" and windowName does not contain "Workplace" then return "YES"
                    end repeat
                end if
                return "NO"
            end tell
            ''', "Zoom (Desktop App)"),

            # System Events names processes after the executable (MSTeams)
            ("Microsoft Teams", f'''
            tell application "System Events"
                if exists (process "MSTeams") then
                    set windowList to name of every window of process "MSTeams"
                    set mainPages to {{"Microsoft Teams", "Settings", "Activity", ¬
                        "Chat", "Calendar", "Teams", "Calls"}}
                    repeat with windowName in windowList
                        set windowTitle to windowName as string
                        if windowTitle contains " | Call" or windowTitle contains "Calling" then
                            return "YES"
                        end if
                        set checkSize to false
                        if windowTitle contains " | Microsoft Teams" then
                            set AppleScript's text item delimiters to " | "
                            set titleParts to text items of windowTitle
                            set AppleScript's text item delimiters to ""
                            if (count of titleParts) = 2 then
                                set titlePart to item 1 of titleParts
                                if titlePart contains "Meeting" then
                                    return "YES"
                                end if
                                set checkSize to titlePart is not in mainPages
                            end if
                        else
                            -- New Teams 2.x: the in-meeting window is a large,
                            -- separate window titled with the meeting subject,
                            -- without the classic " | Microsoft Teams" suffix.
                            -- Treat any large window that is not a known main-UI
                            -- window as an active call. Pop-out chat windows also
                            -- match (accepted trade-off; see README).
                            set checkSize to windowTitle is not in mainPages
                        end if
                        if checkSize then
                            try
                                set wSize to size of window windowTitle of process "MSTeams"
                                if (item 1 of wSize) > {min_w} and (item 2 of wSize) > {min_h} then
                                    return "YES"
                                end if
                            end try
                        end if
                    end repeat
                end if
                return "NO"
            end tell
            ''', "Microsoft Teams (Desktop App)"),

            ("Telegram", _call_title_script("Telegram"), "Telegram (Desktop App)"),
            # shortcut: any 2nd window (e.g. media viewer) counts as a call,
            # tighten once call-window titles are verified
            ("WhatsApp", _call_title_script("WhatsApp", min_windows=2), "WhatsApp (Desktop App)"),
            ("Signal", _call_title_script("Signal", min_windows=2), "Signal (Desktop App)"),
        ]

    def _run_script(self, script, timeout=3):
        """Run AppleScript; returns 'NO' when the app isn't running."""
        try:
            result = subprocess.run(
                ['osascript', '-e', script],
                capture_output=True, text=True, timeout=timeout,
            )
            if result.returncode != 0:
                _debug(f"AppleScript failed: {' '.join(result.stderr.split())[:200]}")
                return "NO"
            return result.stdout.strip()
        except subprocess.TimeoutExpired:
            _debug("Script timeout (app may not be running)")
            return "NO"
        except Exception as e:
            _debug(f"Script exception: {e}")
            return "NO"

    # ── Process pre-filter ────────────────────────────────────

    def _refresh_process_list(self):
        """Refresh cached process list via `ps` (fast, ~0.05s for all processes)."""
        now = time.time()
        if now - self._ps_cache_time < 1:
            return
        try:
            result = subprocess.run(
                ['ps', '-eo', 'comm='],
                capture_output=True, text=True, timeout=2,
            )
            self._ps_cache = result.stdout
            self._ps_cache_time = now
        except Exception:
            pass

    def _is_app_running(self, app_key):
        """Check if an app's main executable runs (helpers/extensions don't count)."""
        return f"/{app_key}.app/Contents/MacOS/" in self._ps_cache

    # ── Desktop app detection ─────────────────────────────────

    def _check_desktop_apps(self):
        """Check running desktop apps for active calls; returns platform name or None."""
        self._refresh_process_list()
        for app_key, script, name in self._desktop_checks:
            if not self._is_app_running(app_key):
                _debug(f"{app_key}: not running")
                continue
            if self._run_script(script) == "YES":
                _debug(f"{name}: active")
                return name
            _debug(f"{app_key}: not detected")

        _debug("No desktop app calls detected")
        return None

    # ── Browser tab detection ─────────────────────────────────

    def _check_browser_tabs(self):
        """Check running browsers for meeting URLs; returns (bool, platform_name)."""
        self._refresh_process_list()

        for app_name, mic_fragment in self.BROWSERS.items():
            if not self._is_app_running(app_name):
                continue

            display_name = "Edge" if "Edge" in app_name else app_name.removeprefix("Google ")
            # One Apple Event for all tab URLs; matching happens in Python.
            # The running guard stops a just-quit browser from being relaunched.
            urls = self._run_script(
                f'if application "{app_name}" is running then tell application '
                f'"{app_name}" to get URL of every tab of every window',
                timeout=5)
            for svc, (fragments, label) in MEETING_URL_PATTERNS.items():
                if any(fragment in urls for fragment in fragments):
                    # A tab left open after the meeting has no mic; None = scan failed
                    mic_users = _mic_input_bundle_ids()
                    if mic_users is not None and not _uses_mic(mic_users, mic_fragment):
                        _debug(f"{display_name}: {svc} tab open but mic idle")
                        break
                    _debug(f"{display_name}: {svc} meeting found")
                    return True, f"{display_name} ({label})"

        return False, None

    # ── Aggregated check ─────────────────────────────────────

    def is_on_call(self):
        """Check all platforms; returns (is_on_call, platform_name)."""
        _debug(f"[{_timestamp()}] Checking call status...")

        # Desktop apps (only checks running apps via ps pre-filter)
        platform = self._check_desktop_apps()
        if platform:
            return True, platform

        # Browser tabs before mic apps: an idle-overridden Kumospace must not
        # hide a real browser meeting
        detected, browser_name = self._check_browser_tabs()
        if detected:
            return True, browser_name

        # Apps detected by active microphone capture (scan only if one is running)
        running = [(frag, name) for frag, name in MIC_APPS.items()
                   if self._is_app_running(name)]
        mic_users = (_mic_input_bundle_ids() or set()) if running else set()
        _debug(f"Mic input: {', '.join(sorted(mic_users)) or 'none'}")
        for fragment, name in running:
            platform = f"{name} (Desktop App)"
            if not _uses_mic(mic_users, fragment):
                continue
            # Unknown camera (None) falls back to mic only
            if platform in MIC_PLATFORMS and _camera_in_use() is False:
                _debug(f"{platform}: mic open but camera off (focus mode)")
                continue
            _debug(f"{platform}: active")
            return True, platform

        _debug("No calls detected")
        return False, None


# ── Status History ───────────────────────────────────────────


class StatusLogger:
    """Append-only TSV history log; never crashes the monitor on I/O errors."""

    def __init__(self, path=HISTORY_LOG_PATH):
        self.path = path
        self.enabled = True
        self._warned = False

    def append(self, state, message, when=None):
        """Append one transition line: <ISO timestamp>\\t<state>\\t<message>."""
        if not self.enabled:
            return
        try:
            timestamp = (when or datetime.now()).isoformat(timespec='seconds')
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(f"{timestamp}\t{state}\t{message}\n")
        except OSError as e:
            if not self._warned:
                print(f"WARN: history log write failed ({e}); disabling history writes",
                      file=sys.stderr)
                self._warned = True
            self.enabled = False

    def load(self):
        """Parse the log into an ordered list of (datetime, state, message)."""
        entries = []
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.rstrip("\n").split("\t", 2)
                    if len(parts) != 3:
                        continue
                    try:
                        timestamp = datetime.fromisoformat(parts[0])
                    except ValueError:
                        continue
                    entries.append((timestamp, parts[1], parts[2]))
        except OSError:
            pass
        return entries


class BrightnessStore:
    """Persists the last chosen brightness; never crashes the monitor."""

    def __init__(self, path=BRIGHTNESS_SAVE_PATH):
        self.path = path
        self._warned = False

    def load(self):
        """Return the saved brightness (0-100), or None if unreadable/corrupt."""
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                return max(0, min(100, int(f.read().strip())))
        except (OSError, ValueError):
            return None

    def save(self, value):
        """Best-effort write of the brightness value; warns once on failure."""
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                f.write(f"{value}\n")
        except OSError as e:
            if not self._warned:
                print(f"WARN: brightness save failed ({e})", file=sys.stderr)
                self._warned = True


SEPARATOR_WIDTH = 60
SUMMARY_STATES = (("ACTIVE", "Active"), ("AWAY", "Away"),
                  ("IDLE", "Idle"), ("OFF", "Off"))


def render_history(entries):
    """Print the last HISTORY_REPLAY_DAYS days, with a separator and summary per day."""
    now = datetime.now()
    first_day = now.date() - timedelta(days=HISTORY_REPLAY_DAYS - 1)
    days = {}
    for entry in entries:
        days.setdefault(entry[0].date(), []).append(entry)
    carry_state = None
    for day in sorted(days):
        day_entries = days[day]
        prev_state, carry_state = carry_state, day_entries[-1][1]
        if day < first_day:
            continue
        label = day.isoformat()
        padding = max(2, SEPARATOR_WIDTH - len(label) - 4)
        print(f"── {label} {'─' * padding}")
        for timestamp, state, message in day_entries:
            emoji = STATE_EMOJI.get(state, "•")
            print(f"[{timestamp.strftime('%H:%M:%S')}] {emoji} {message}")
        summary = _day_summary(day_entries, day, now, prev_state)
        if summary:
            print(summary)


def _day_summary(day_entries, day, now, carry_state=None):
    """Compute the 📊 summary row: call count/duration plus time per state.

    carry_state is the last state of the previous day; it fills midnight to
    the first entry (a carried call adds time, not a second call).
    """
    day_start = datetime.combine(day, datetime.min.time())
    day_end = day_start + timedelta(days=1)
    cap = min(now, day_end)
    calls = 0
    call_seconds = 0
    state_seconds = {}
    if carry_state:
        state_seconds[carry_state] = int((day_entries[0][0] - day_start).total_seconds())
        if carry_state == "CALL":
            call_seconds = state_seconds["CALL"]
    for i, (timestamp, state, _message) in enumerate(day_entries):
        if i + 1 < len(day_entries):
            nxt = day_entries[i + 1][0]
        else:
            nxt = cap
        interval = max(0, int((nxt - timestamp).total_seconds()))
        state_seconds[state] = state_seconds.get(state, 0) + interval
        if state == "CALL":
            calls += 1
            call_seconds += interval
    parts = []
    if calls or call_seconds:
        calls = max(calls, 1)  # a call carried past midnight
        noun = "call" if calls == 1 else "calls"
        parts.append(f"{calls} {noun} ({_format_duration(call_seconds)})")
    for state, label in SUMMARY_STATES:
        seconds = state_seconds.get(state, 0)
        if seconds > 0:
            parts.append(f"{label} {_format_duration(seconds)}")
    if not parts:
        return ""
    return f"📊 {day.isoformat()}: " + " · ".join(parts)


# ── Status Monitor ───────────────────────────────────────────


class StatusMonitor:
    """Coordinates call detection, idle detection, and LED state."""

    def __init__(self, luxafor, call_detector, idle_detector, logger=None):
        self.luxafor = luxafor
        self.call_detector = call_detector
        self.idle_detector = idle_detector
        self.logger = logger or StatusLogger()

        self.state = "ACTIVE"
        self.call_start_time = None
        self.current_platform = None
        self.missed_checks = 0
        self.last_idle_check = 0.0
        self.idle_status = (0, False)
        self.last_refresh = time.time()
        self.last_tick = time.time()

    def log(self, message, state):
        """Print a timestamped status line and persist it to history."""
        print(f"[{_timestamp()}] {STATE_EMOJI[state]} {message}")
        self.logger.append(state, message)

    def _set_state(self, state, message):
        """Transition to a new state: set LED, print, and persist."""
        self.state = state
        self.luxafor.set_color(*STATE_COLORS[state])
        self.log(message, state)

    def _handle_call_start(self, platform_name):
        """Transition to on-call state."""
        suffix = f" on {platform_name}" if platform_name else ""
        self._set_state("CALL", f"On call{suffix}")
        self.call_start_time = time.time()
        self.current_platform = platform_name

    def _handle_call_end(self):
        """Transition back to active after a call (user was just at computer)."""
        tag = f" [{self.current_platform}]" if self.current_platform else ""
        duration = int(time.time() - self.call_start_time) if self.call_start_time else 0
        if duration >= MIN_CALL_DURATION:
            message = f"Active{tag} (call ended - duration: {_format_duration(duration)})"
        else:
            message = f"Active{tag} (call ended)"

        self.call_start_time = None
        self.current_platform = None
        self._set_state("ACTIVE", message)

    def _handle_idle(self, idle_seconds, screen_locked):
        """Update LED based on idle thresholds."""
        if idle_seconds >= OFF_THRESHOLD or screen_locked:
            if self.state != "OFF":
                reason = "screen locked" if screen_locked else f"{int(idle_seconds // 60)} min idle"
                self._set_state("OFF", f"Off ({reason})")

        elif idle_seconds >= IDLE_THRESHOLD:
            if self.state != "IDLE":
                self._set_state("IDLE", f"Idle/Away ({int(idle_seconds // 60)} min inactive)")

        elif idle_seconds >= ACTIVE_THRESHOLD:
            if self.state in ("ACTIVE", "STOP"):
                self._set_state("AWAY", "Stepped away")

        elif self.state != "ACTIVE":
            self._set_state("ACTIVE", "Active")

    def _idle_status(self, force=False):
        """(idle seconds, screen locked), re-read at most every IDLE_CHECK_INTERVAL."""
        if force or time.time() - self.last_idle_check >= IDLE_CHECK_INTERVAL:
            self.last_idle_check = time.time()
            self.idle_status = (self.idle_detector.get_idle_time_seconds(),
                                self.idle_detector.is_screen_locked())
        return self.idle_status

    def _handle_wake(self):
        """Close history at the last check so sleep isn't counted; re-log state fresh."""
        self.logger.append("STOP", "Mac asleep", when=datetime.fromtimestamp(self.last_tick))
        self.state = "STOP"
        self.call_start_time = self.current_platform = None
        self.missed_checks = 0
        self.last_idle_check = 0.0

    def tick(self):
        """Run one iteration of the monitoring loop."""
        if time.time() - self.last_tick > SLEEP_GAP:
            self._handle_wake()
        # Stamped before the check, so a sleep starting mid-check is caught too
        self.last_tick = time.time()
        in_call, platform = self.call_detector.is_on_call()
        if in_call and platform in MIC_PLATFORMS:
            idle_secs, screen_locked = self._idle_status()
            # shortcut: a listen-only virtual-office call goes idle at 30 min,
            # fine while mic-only apps are spaces, not meetings
            if screen_locked or idle_secs >= IDLE_THRESHOLD:
                in_call = False

        # One slow or failed check must not end a call
        if in_call:
            self.missed_checks = 0
        elif self.state == "CALL":
            self.missed_checks += 1
            in_call = self.missed_checks < CALL_END_MISSES

        if in_call:
            if self.state != "CALL":
                self._handle_call_start(platform)
            elif platform:
                self.current_platform = platform
        else:
            call_ended = self.state == "CALL"
            if call_ended:
                self._handle_call_end()
            self._handle_idle(*self._idle_status(force=call_ended))

        # Re-send the colour so a replugged light comes back without a state change
        if time.time() - self.last_refresh >= RECONNECT_INTERVAL:
            self.last_refresh = time.time()
            self.luxafor.set_color(*STATE_COLORS[self.state])


# ── Entry point ──────────────────────────────────────────────


# Interpreter directly followed by the script, so `python3 -m pylint
# luxafor_call_monitor.py` and imports are never matched (pgrep -f regex)
INSTANCE_PATTERN = r"[Pp]ython[0-9.]* [^ ]*luxafor_call_monitor\.py"


def _other_running_instances():
    """Return PIDs of other running copies of this script, if any."""
    try:
        result = subprocess.run(
            ["pgrep", "-f", INSTANCE_PATTERN],
            capture_output=True, text=True, timeout=5)
    except Exception:
        return []
    return [pid for pid in result.stdout.split()
            if pid.isdigit() and int(pid) != os.getpid()]


def resolve_brightness(flag_value, store):
    """Resolve the startup default brightness: flag > saved value > 75."""
    if flag_value is not None:
        return max(0, min(100, flag_value))
    saved = store.load()
    return DEFAULT_BRIGHTNESS if saved is None else saved


def prompt_brightness(default, store):
    """Ask for LED brightness on a TTY (15s window); Enter accepts default.

    Runs before the device is opened, so Ctrl+C here needs no cleanup.
    """
    try:
        print(f"Select LED brightness 0-100 (default {default}, "
              f"{BRIGHTNESS_PROMPT_TIMEOUT}s): ", end="", flush=True)
        ready, _, _ = select.select([sys.stdin], [], [],
                                    BRIGHTNESS_PROMPT_TIMEOUT)
        if not ready:
            print(f"no input in {BRIGHTNESS_PROMPT_TIMEOUT}s — "
                  f"using default {default}")
            return default
        text = sys.stdin.readline().strip()
        if not text:
            # Bare Enter or Ctrl+D (EOF) — accept the default
            value = default
        else:
            try:
                value = max(0, min(100, int(text)))
            except ValueError:
                print(f"invalid input — using default {default}")
                return default
        store.save(value)
        print(f"✓ Brightness {value} (saved for next run)")
        return value
    except KeyboardInterrupt:
        print("\nGoodbye!")
        sys.exit(0)


def _launchd_agent_pid():
    """Return the PID of the launchd agent, or None if it is not running."""
    try:
        result = subprocess.run(
            ["launchctl", "print", f"gui/{os.getuid()}/{LAUNCHD_AGENT_LABEL}"],
            capture_output=True, text=True, timeout=5)
        if result.returncode != 0:
            return None
        for line in result.stdout.splitlines():
            if line.strip().startswith("pid ="):
                return int(line.split("=")[1])
    except Exception:
        return None
    return None


def _pid_alive(pid):
    """Return True if the process with the given PID still exists."""
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _bootout_launchd_agent():
    """Boot out the launchd agent so KeepAlive does not respawn it."""
    try:
        result = subprocess.run(
            ["launchctl", "bootout", f"gui/{os.getuid()}/{LAUNCHD_AGENT_LABEL}"],
            capture_output=True, text=True, timeout=10)
    except Exception:
        return False
    return result.returncode == 0


def _stop_other_instances(pids):
    """Stop the given other monitor instances; returns True if all are gone."""
    all_victims = [int(pid) for pid in pids]
    victims = list(all_victims)

    agent_pid = _launchd_agent_pid()
    if (agent_pid is not None and agent_pid != os.getpid()
            and agent_pid in victims):
        print(f"Taking over from the launchd agent (PID {agent_pid})...",
              flush=True)
        if _bootout_launchd_agent():
            print("  Agent returns automatically at next login; to restore now:",
                  flush=True)
            print(f"    launchctl bootstrap gui/$(id -u) {LAUNCHD_AGENT_PLIST_PATH}",
                  flush=True)
            victims.remove(agent_pid)
        else:
            print("  WARN: could not stop the launchd agent service — KeepAlive "
                  "may respawn it; stopping the process directly instead.", flush=True)

    for pid in victims:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            print(f"  WARN: no permission to stop PID {pid} "
                  "(started as another user?)", flush=True)

    deadline = time.time() + 5
    while time.time() < deadline and any(_pid_alive(pid) for pid in all_victims):
        time.sleep(0.2)

    survivors = [pid for pid in all_victims if _pid_alive(pid)]
    sigkilled = False
    for pid in survivors:
        try:
            os.kill(pid, signal.SIGKILL)
            sigkilled = True
        except ProcessLookupError:
            pass
        except PermissionError:
            print(f"  WARN: could not kill PID {pid} — connect will likely "
                  "fail (exit 3).", flush=True)
    if sigkilled:
        deadline = time.time() + 1
        while time.time() < deadline and any(_pid_alive(pid) for pid in survivors):
            time.sleep(0.2)
        print("  Note: a killed instance runs no cleanup — the light may stay "
              "lit until the next successful start.", flush=True)

    alive = [str(pid) for pid in all_victims if _pid_alive(pid)]
    if alive:
        print(f"  WARN: PID {'/'.join(alive)} is still running", flush=True)
        return False
    print(f"✓ Previous instance (PID {'/'.join(pids)}) stopped", flush=True)
    return True


def _on_sigterm(signum, frame):
    """Raise KeyboardInterrupt so SIGTERM runs the normal cleanup path."""
    raise KeyboardInterrupt


def main():
    """Main entry point: parse args, set up components, run loop."""
    parser = argparse.ArgumentParser(description=f'Luxafor Call Monitor - VERSION {VERSION}')
    parser.add_argument('--brightness', type=int, metavar='LEVEL',
                        help='Set LED brightness (0-100, default: last saved or 75)')
    parser.add_argument('--debug', action='store_true', help='Enable debug output')
    parser.add_argument('--stop', action='store_true',
                        help='Stop any running monitor instance and exit')
    args = parser.parse_args()

    if args.stop:
        others = _other_running_instances()
        if not others:
            print("No running monitor instance found.")
            sys.exit(1)
        if not _stop_other_instances(others):
            sys.exit(1)
        sys.exit(0)

    print(BANNER)
    logger = StatusLogger()
    if sys.stdin.isatty():
        render_history(logger.load())
        print()
    else:
        # launchd/pipe: line-buffer stdout so the log shows the current run
        sys.stdout.reconfigure(line_buffering=True)

    store = BrightnessStore()
    default_brightness = resolve_brightness(args.brightness, store)
    brightness = (prompt_brightness(default_brightness, store) if sys.stdin.isatty()
                  else default_brightness)

    others = _other_running_instances()
    if others:
        print(f"Another monitor instance detected (PID {'/'.join(others)}) — "
              "taking over.")
        _stop_other_instances(others)

    # launchd: keep running and retry instead of a KeepAlive restart loop
    luxafor = LuxaforController(brightness=brightness, fatal=sys.stdin.isatty())
    call_detector = CallDetector()
    idle_detector = IdleDetector()

    if args.debug:
        global DEBUG  # pylint: disable=global-statement
        DEBUG = True
        print("✓ Debug mode enabled")

    print()
    monitor = StatusMonitor(luxafor, call_detector, idle_detector, logger)
    luxafor.set_color(*STATE_COLORS["ACTIVE"])
    monitor.log("Active", "ACTIVE")

    signal.signal(signal.SIGTERM, _on_sigterm)
    signal.signal(signal.SIGHUP, _on_sigterm)  # Terminal window closed

    try:
        while True:
            monitor.tick()
            time.sleep(CALL_CHECK_INTERVAL)
    except KeyboardInterrupt:
        print("\n\nStopping monitor...")
        # STOP is not a summary state, so downtime is not counted as the last state
        monitor.log("Stopped", "STOP")
        luxafor.set_color(*STATE_COLORS["OFF"])
        luxafor.close()
        print("✓ Luxafor turned off")
        print("Goodbye!")


if __name__ == "__main__":
    main()

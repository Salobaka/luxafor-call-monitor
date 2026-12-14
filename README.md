# 🚨 Luxafor Automatic Call Indicator - VERSION 8.5

Turn your Luxafor **RED** during calls, **YELLOW** when active, **GREEN** when stepped away, **BLUE** when idle, **OFF** when away!

## 📊 Status Colors

| Color | Status | Trigger |
|-------|--------|---------|
| 🔴 **RED** | On a call (DO NOT DISTURB) | Any call detected |
| 🟡 **YELLOW** | Active at computer | Idle < 5 min, not on call |
| 🟢 **GREEN** | Stepped away | 5-30 minutes of inactivity |
| 🔵 **BLUE** | Idle/Away | 30+ minutes of inactivity |
| ⚫ **OFF** | Long idle | 60+ minutes OR screen locked |

## ⏱️ How Idle Detection Works

**Activity Detection:**
- Monitors mouse movement and keyboard input using macOS system APIs
- Checks if screen is locked
- Updates every 3 seconds (optimized: idle checked every 30s)

**Status Transitions:**
1. **Active (YELLOW)** → Idle < 5 minutes (using the computer)
2. **Stepped away (GREEN)** → 5-30 minutes of no activity
3. **Idle (BLUE)** → After 30 minutes of no activity
4. **Off (BLACK)** → After 60 minutes OR when screen is locked
5. **Active (YELLOW)** → Immediately when you move the mouse or type

**Priority System:**
- 🔴 **Calls always take priority** - Even if idle, joining a call turns it RED
- 🟡 **Activity shows yellow** - Using the computer shows you're busy working
- 🟢 **Stepped away is green** - 5+ min idle means you stepped away briefly
- 🔵 **Idle is automatic** - No manual status setting needed

## 🎯 Supported Platforms

**Desktop Apps:**
- ✅ Zoom (including screen sharing)
- ✅ Microsoft Teams
- ✅ Slack Huddle
- ✅ Telegram
- ✅ WhatsApp
- ✅ Signal
- ✅ Discord
- ✅ Skype
- ✅ FaceTime
- ✅ Kumospace (while the app is capturing the microphone; macOS 14+)

**Browsers (Chrome, Safari, Edge):**
- ✅ Google Meet
- ✅ Microsoft Teams web
- ✅ Zoom web
- ✅ Slack Huddle web

**Firefox:** any page using the microphone counts as a call (Firefox has no
AppleScript tab URLs; same idle/lock override as Kumospace)

## ⚡ Quick Start

### 1️⃣ Install Python Library
```bash
pip3 install hidapi
```

### 2️⃣ Start the Monitor
```bash
python3 luxafor_call_monitor.py
```

**Brightness prompt** — on interactive starts the monitor asks for LED brightness (0-100) with a 15-second window. Press Enter to accept the default; your choice is saved to `~/.luxafor_brightness` and offered as the default next time. No input within 15 seconds → the default is used and nothing is saved. Non-interactive starts (Launch Agent, pipes) never prompt and add no delay.

**Optional: Set brightness (0-100)** — one-shot override for that run; in a terminal it also preselects the prompt default:
```bash
python3 luxafor_call_monitor.py --brightness 50
```

**Optional: Debug mode** — see exactly what's being detected:
```bash
python3 luxafor_call_monitor.py --debug
```

**Automatic takeover** — starting the monitor stops any already-running instance (including the Launch Agent) and takes over the Luxafor. The agent returns automatically at the next login.

**Stop any running instance:**
```bash
python3 luxafor_call_monitor.py --stop
```

### 3️⃣ Join a Call
That's it! Your Luxafor will automatically turn 🔴 **RED** when you join a call and 🟡 **YELLOW** when active.

**Example Output:**
```
[15:05:30] 🔴 On call on Telegram - DO NOT DISTURB
[15:08:45] 🟡 Active [Telegram] (call ended - duration: 3m 15s)
```

The monitor will show which platform you're using (Telegram, Zoom, Microsoft Teams, Slack Huddle, WhatsApp, or browser name).

## 🛑 Stopping

- **One command** (stops any running instance, manual or Launch Agent):
  ```bash
  python3 luxafor_call_monitor.py --stop
  ```
  Stopping the Launch Agent this way lasts until the next login — restore it sooner with:
  ```bash
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.luxafor.callmonitor.plist
  ```
- **Ctrl+C** in the Terminal window (foreground/manual run); closing the
  Terminal window also stops it cleanly (light off, "Stopped" logged)
- Raw alternative for the agent: `launchctl bootout gui/$(id -u)/com.luxafor.callmonitor`

## 🔧 Requirements

- macOS
- Python 3.7+
- Luxafor USB device (plugged in)
- Chrome (stable, Beta, Dev, or Canary) or Safari for web calls

## 📖 How It Works

The monitor uses multiple detection methods with optimized performance:

### Desktop Apps - Window Title Detection
**Zoom:**
- Checks for "Zoom Meeting" in window titles
- Excludes "Zoom Workplace" to avoid false positives
- Checks participant count format: "Zoom (3)"
- Also matches share, floating video and annotation windows

**Slack, WhatsApp, Signal:**
- Checks if the app is running
- Reads window titles to detect active meetings/calls
- WhatsApp and Signal also treat 2+ windows as a call (call overlay detection;
  any second window, e.g. a media viewer, also triggers it)

**Telegram:**
- Checks window titles for "call" (any case, so "Calling" matches too)

### Desktop Apps - Microphone Detection
**Kumospace:**
- Window title never changes during a call, so the monitor asks CoreAudio
  which processes are capturing microphone input (macOS 14+)
- A call counts as active while a `*kumospace*` process has the mic running
  **and** a camera is on (CoreMediaIO). Kumospace keeps the mic open in focus
  mode too, so focus mode or a camera-off chat doesn't turn the light red. If
  the camera can't be read, the mic alone counts
- Kumospace keeps the mic open while you sit in the space, so a locked screen
  or 30+ min without keyboard/mouse input overrides it (lock the screen when
  you step away). A long listen-only Kumospace call therefore goes blue at
  30 min — move the mouse now and then
- The CoreAudio scan only runs while `Kumospace.app` is running
- Firefox uses the same mic check (shows as "Firefox (Desktop App)") but has no
  idle/lock override, since its mic means a real meeting
- Add more apps via `MIC_APPS` in `luxafor_call_monitor.py`

### Desktop Apps - Window Size Heuristic
**Microsoft Teams:**
- Reads windows of the `MSTeams` process (the Teams executable name)
- Legacy (classic Teams, retired): detects "Meeting Name | Microsoft Teams" and " | Call" titles
- New Teams 2.x: the in-meeting window is a large, separate window titled with
  the meeting subject (no suffix). Any window >800x600 that isn't a known
  main-UI window (Microsoft Teams, Activity, Chat, Calendar, Teams, Calls,
  Settings) counts as a call
- Known trade-off: a popped-out chat window (titled with the chat name and
  larger than 800x600) also triggers call mode — close pop-out chats or
  resize them below 800x600

### Browser Tabs (All platforms)
- Checks Chrome, Safari, and Edge tabs
- Looks for meeting URLs (meet.google.com, Zoom web client `zoom.us/wc/`,
  slack.com/huddle; Teams meetings match `meetup-join` or `teams.live.com/meet`)
  so all-day background Teams tabs and the Zoom `/j/` launcher page left open
  after the Zoom app takes over don't keep the light red
- A meeting tab counts only while that browser is using the microphone, so a
  tab left open after the meeting ends turns the light off (if the mic check
  fails, the tab alone counts)
- Checked before Kumospace, so a real browser meeting shows even while
  Kumospace is overridden by idle time
- **Shows specific service**: "Chrome (Google Meet)", "Safari (Teams)", etc.
- Reads all tab URLs of a browser in one request, so many open tabs stay fast
- Only asks browsers that are running, so a browser you just quit is never relaunched

### Detection Frequency
- **Calls**: Checked every **3 seconds** (high priority); a call ends only after
  2 checks in a row find no call, so one slow check doesn't flash the light
- **Idle status**: Checked every **30 seconds** (optimized)
- **Debug mode** available to see exactly what's being detected

## ⚙️ Customization

### Adjust LED Brightness

Interactive starts show a brightness prompt:

```
Select LED brightness 0-100 (default 75, 15s):
```

- Type `0`-`100` and press Enter (values outside the range are clamped to 0/100)
- Press Enter alone to accept the default — the shown default is saved
- The choice is saved to `~/.luxafor_brightness` and becomes the default on the next start
- No input within 15 seconds → the default is used and nothing is saved

`--brightness` is a one-shot override: it skips the saved default for that run, and in a terminal it also preselects the prompt default:

```bash
python3 luxafor_call_monitor.py --brightness 50
```

To change the persistent default, either start the monitor in a terminal and pick a new value at the prompt, or edit `~/.luxafor_brightness` directly (a single number 0-100).

**Brightness Examples:**
- `0` = Off
- `25` = Very dim (good for dark rooms)
- `50` = Medium (balanced)
- `75` = Default (recommended)
- `100` = Maximum brightness

### Change Idle Timers

Edit the timing constants near the top of `luxafor_call_monitor.py`:

```python
# Time thresholds (in seconds)
IDLE_THRESHOLD = 30 * 60  # 30 minutes
OFF_THRESHOLD = 60 * 60   # 1 hour
```

Change to your preferred times:
```python
IDLE_THRESHOLD = 15 * 60  # 15 minutes
OFF_THRESHOLD = 30 * 60   # 30 minutes
```

### Change Status Colors

Edit the `STATE_COLORS` dict near the top of `luxafor_call_monitor.py` (values are 0-255 Red, Green, Blue):

```python
STATE_COLORS = {
    "CALL": (255, 0, 0),     # busy color, e.g. (255, 165, 0) for orange
    "AWAY": (0, 255, 0),      # stepped-away color
    "IDLE": (0, 0, 255),      # idle color, e.g. (255, 255, 0) for yellow
}
```

### Adjust Performance Settings

Edit the timing constants near the top of `luxafor_call_monitor.py`:

```python
# Current (balanced)
CALL_CHECK_INTERVAL = 3   # Check calls every 3 seconds
IDLE_CHECK_INTERVAL = 30  # Check idle every 30 seconds

# More aggressive (battery saver)
CALL_CHECK_INTERVAL = 5   # Check calls every 5 seconds
IDLE_CHECK_INTERVAL = 60  # Check idle every 60 seconds

# Less aggressive (faster response)
CALL_CHECK_INTERVAL = 2   # Check calls every 2 seconds
IDLE_CHECK_INTERVAL = 20  # Check idle every 20 seconds
```

## 🔄 Auto-Start at Login

### Method 1: Simple Terminal Approach
1. Open Terminal
2. Run: `python3 /path/to/luxafor_call_monitor.py`
3. Minimize Terminal window

### Method 2: Launch Agent (Recommended)

The monitor runs under launchd, logs to `~/Library/Logs/luxafor-call-monitor.log` (stdout) and `.err.log` (stderr), and skips the history replay (last 7 days of `~/.luxafor_status_history.log` with per-day summaries; time the Mac was asleep is logged as "Mac asleep" and not counted) when stdin is not a terminal. stdout is line-buffered in non-interactive mode, so the log always reflects the current run.

1. Create file: `~/Library/LaunchAgents/com.luxafor.callmonitor.plist`
2. Add this content (adjust the Python and script paths for your machine):
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.luxafor.callmonitor</string>
    <key>ProgramArguments</key>
    <array>
        <string>/opt/homebrew/bin/python3</string>
        <string>/Users/zabrus/Documents/luxafor-call-monitor/luxafor_call_monitor.py</string>
    </array>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/Users/zabrus/Library/Logs/luxafor-call-monitor.log</string>
    <key>StandardErrorPath</key>
    <string>/Users/zabrus/Library/Logs/luxafor-call-monitor.err.log</string>
</dict>
</plist>
```
3. Load it (starts immediately and at every login):
   ```bash
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.luxafor.callmonitor.plist
   ```
4. Stop/unload:
   ```bash
   launchctl bootout gui/$(id -u)/com.luxafor.callmonitor
   ```
5. Start it again without re-logging in (e.g. after plugging the Luxafor in):
   ```bash
   launchctl kickstart gui/$(id -u)/com.luxafor.callmonitor
   ```

**Notes:**
- The plist must invoke Homebrew Python (`/opt/homebrew/bin/python3`) explicitly: launchd's PATH resolves `python3` to the system Python, which does not have the `hid` module.
- `KeepAlive` makes launchd restart the monitor whenever it exits. If the Luxafor is missing at login, the agent keeps running (one `WARN: Luxafor not connected` line in the log) and connects within ~30s of the device appearing — no restart loop, no manual `kickstart` needed.
- **Exit codes**: `0` stopped normally (Ctrl+C or SIGTERM) · `3` `no_device_found` (manual Terminal run only: Luxafor missing at start, **or** another instance already holds the device) · `1` unexpected error. Check with `launchctl list | grep luxafor` (middle column) or the log files.
- **Mid-run device loss**: unplug → the monitor retries reconnection every ~30s (one `WARN: Luxafor not connected` line in the log); re-plug → the current colour comes back within ~30s, no restart needed.
- Non-interactive defaults: brightness = last saved value (`~/.luxafor_brightness`) or 75 — the prompt needs a TTY and never runs here (add `<string>--brightness</string><string>N</string>` to `ProgramArguments` to override for agent runs); debug off (add `<string>--debug</string>` to enable).
- **Automation permissions**: the first launchd-triggered run may prompt for osascript Automation permission (System Events, browsers). If call detection silently fails, grant it in System Settings → Privacy & Security → Automation, then `kickstart` again.
- Running the script manually while the agent is active now **takes over**: the new instance boots the agent out (so KeepAlive doesn't respawn it) and connects to the Luxafor. The agent returns automatically at the next login; restore it immediately with `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.luxafor.callmonitor.plist`.

## ❓ Troubleshooting

### Closed Apps / Browsers

**This is NOT an error!**

If an app or browser is closed, the monitor simply reports "no call" for that platform. This is normal behavior:
- ✅ Chrome not running? → No browser calls detected (normal)
- ✅ Teams closed? → No Teams calls detected (normal)
- ✅ Slack not open? → No Slack huddles detected (normal)

The monitor will continue checking all platforms every 3 seconds. When you open an app and join a call, it will be detected automatically.

**You will NOT see error messages for closed apps** - the monitor handles this gracefully.

### Browser Detection Not Working (Google Meet, etc.)

**THIS IS THE MOST COMMON ISSUE!**

If the script shows "No calls detected" when you're in a Google Meet:

1. **Enable debug mode**:
   ```bash
   python3 luxafor_call_monitor.py --debug
   ```

2. **Grant Terminal permissions**:
   - Go to **System Preferences → Security & Privacy → Privacy**
   - Click **Automation** in the left sidebar
   - Find **Terminal** in the list
   - ✓ Enable **Google Chrome** (if you use Chrome)
   - ✓ Enable **Safari** (if you use Safari)
   - ✓ Enable **Microsoft Edge** (if you use Edge)

3. **Restart Terminal** and try again

4. **Try the AppleScript directly** (for Chrome):
   ```bash
   osascript -e 'if application "Google Chrome" is running then tell application "Google Chrome" to get URL of every tab of every window'
   ```
   If this shows "Not authorized", you definitely need to grant permissions.

### Slack Huddle Not Ending

While you are connected to a huddle, Slack adds 🏠 to its main window title;
the monitor looks only for that marker (channel names like `huddle-notes` never count).

If still doesn't work:
1. Enable debug mode: `python3 luxafor_call_monitor.py --debug`
2. Leave the huddle and watch the output
3. You should see: `[DEBUG] Slack (Desktop App): active` appear and disappear

### MS Teams Not Detected (Desktop App or Web)

The monitor supports **new Teams 2.x**. If detection fails:

1. **Enable debug mode**: `python3 luxafor_call_monitor.py --debug`
2. **Join a Teams call** and watch the output — AppleScript errors (e.g.
   missing permissions) are only visible in debug mode
3. **Check Automation permissions**: the monitor needs permission to send
   Apple events to **System Events** (desktop apps) and to **each browser**
   (web meetings). If the light never turns red for web meetings, run the
   monitor once from your terminal and approve the prompt — macOS grants
   Automation per app, so a monitor started elsewhere fails silently

Desktop detection (new Teams 2.x):
- In-meeting windows are large, separate windows titled with the meeting subject
- Any window >800x600 that isn't a known main-UI window counts as a call
- Pop-out chat windows also match — shrink or close them if the light stays red

Web detection matches meeting URLs only (`meetup-join`, `teams.live.com/meet`),
so background Teams tabs (Teams now lives at `teams.cloud.microsoft`) don't keep
the light red.

### Zoom Screen Sharing Not Detected

**Fixed in v7.0+!** When you share your screen in Zoom, the window title changes.

How v7.0+ detects Zoom:
1. Checks for "Zoom Meeting" (regular meetings)
2. Checks for "Meeting" without "Zoom Workplace" (custom meeting titles)
3. Checks for "Zoom" + "(" pattern without "Workplace" (participant count)
4. Excludes Zoom Workplace window to avoid false positives

### Telegram/WhatsApp Not Detected

**Improved in v7.0+!**

Telegram detection works by:
1. Checks window titles for "call" (any case)
2. Avoids false positives from media viewer windows

For WhatsApp:
1. Looks for "call" (any case) in window titles
2. Also treats 2+ open windows as a call (a media viewer triggers it too)

### Zoom Desktop App Not Detected

The script detects Zoom meetings by checking window titles. If it's not working:

1. **Enable debug mode** - Run: `python3 luxafor_call_monitor.py --debug`
2. **Join a Zoom meeting** and watch the debug output
3. **Check permissions**:
   - Go to **System Preferences → Security & Privacy → Privacy → Accessibility**
   - Make sure Terminal has access
   - Go to **Automation** section and enable Terminal for Zoom

### Idle Detection Not Working

1. Enable debug mode to see idle time
2. Check that `ioreg` command works: `ioreg -c IOHIDSystem | grep HIDIdleTime`
3. Idle time should increase when you don't touch mouse/keyboard

### "Could not connect to Luxafor"

- Make sure your Luxafor is plugged in via USB
- Try unplugging and plugging it back in
- Check System Information → USB to see if device is detected
- **Another instance may hold the device** — only possible as a rare simultaneous-start race (takeover normally stops the previous instance before connecting); rerun to take over. The error names the other instance's PID; that's not a hardware problem

### "hidapi not found"

Run: `pip3 install hidapi`

### Permission Errors

Go to **System Preferences → Security & Privacy → Privacy**:
- Give Terminal access to "Automation"
- Give Terminal access to "Accessibility" (if needed)

## 💡 Tips

1. **Calls take priority** - Even if idle, joining a call turns Luxafor RED
2. **Activity shows yellow** - Moving mouse or typing brings you back to YELLOW
3. **Stepped away is green** - 5+ min idle transitions to GREEN
4. **Screen lock = instant off** - Luxafor turns off when you lock your Mac
4. **Debug mode is helpful** - Use it to see exactly what's being detected
5. **Run at startup** - See auto-start instructions above

## 🐛 Debug Mode Output

When debug mode is enabled, you'll see:

```
[18:30:00] Checking call status...
  [DEBUG] Idle time: 5m 23s
  [DEBUG] Running call apps: APPS:Telegram
  [DEBUG] Specific app detected: TELEGRAM
  → ✓ TELEGRAM call detected
[18:30:00] 🔴 On call - DO NOT DISTURB
```

## 🚀 Performance Details (v7.0)

### System Calls Per Hour

| Version | ioreg Calls | AppleScript Calls | Total | Reduction |
|---------|-------------|-------------------|-------|-----------|
| v6.3    | 1,200       | 1,200            | 2,400 | -         |
| v7.0    | 120         | 240              | 360   | **85%**   |

### CPU & Battery Impact

| Version | Average CPU | Peak CPU | Battery Impact |
|---------|-------------|----------|----------------|
| v6.3    | 2-3%        | 5%       | ~2-3%/hour     |
| v7.0    | 1-2%        | 3%       | ~1%/hour       |

### What's Still Fast

Even with optimizations, these remain instant:
- ✅ **Call detection**: Still checks every 3 seconds
- ✅ **Status changes**: Immediate (RED when call starts)
- ✅ **Activity detection**: Returns to YELLOW in 30 seconds max

## 📝 Files Included

- `luxafor_call_monitor.py` - the monitor (use this one!)
- `test_monitor.py` - hardware-free checks (`python3 test_monitor.py`)
- `README.md` - Complete documentation (this file)

---

**Note**: The script needs to run continuously in the background. Keep the Terminal window open or set it up to auto-start at login.

**Version**: 8.5
**Last Updated**: November 2026

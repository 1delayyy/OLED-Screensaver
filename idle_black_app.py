"""
OLED Screensaver - settings app for Wallpaper Engine (Windows, Python 3.8+)
The tray icon is optional: pip install pystray pillow

Goes black after N minutes of no mouse/keyboard input, restores on activity.
Closing the window hides it (to the tray if available, else the taskbar); use Quit to exit.
"""
import ctypes
import hashlib
import icon_art
import json
import locale
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import traceback
import webbrowser
import winreg
import zipfile
import zlib
from ctypes import wintypes
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk
from urllib.parse import quote_plus

try:  # optional - only needed for the system tray icon
    import pystray
    from PIL import Image, ImageDraw
except Exception:
    pystray = Image = ImageDraw = None  # no tray icon, and make_tray_image knows not to try drawing one

APP_NAME = "OLED Screensaver"
APP_VERSION = "1.10.7"
APP_AUTHOR = "Delay"

FROZEN = getattr(sys, "frozen", False)  # True when running as a packaged .exe
if FROZEN:  # an .exe unpacks to a temp folder, so keep settings somewhere permanent
    APP_DIR = Path(os.environ.get("APPDATA", str(Path.home()))) / "OLED Screensaver"
    APP_DIR.mkdir(parents=True, exist_ok=True)
else:
    APP_DIR = Path(__file__).resolve().parent
OLD_SETTINGS = Path(os.environ.get("LOCALAPPDATA", "")) / "IdleBlack" / "settings.json"
SETTINGS_FILE = APP_DIR / "settings.json"
STATE_FILE = APP_DIR / "saved_wallpaper.json"
BLACK_NAME = "idle_black"
WAKE_THRESHOLD = 1.5
TEST_SECONDS = 3       # how long the 'Test now' button stays black before reverting by itself
LOOKBACK_SECONDS = 60   # restore the wallpaper that was showing this long before the screensaver started
STARTUP_VBS = (Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
               / "IdleBlack.vbs")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"   # where Windows looks for logon programs
RUN_VALUE = "OLED Screensaver"
STARTUP_LNK = (Path(os.environ.get("APPDATA", "")) / "Microsoft/Windows/Start Menu/Programs/Startup"
               / f"{APP_NAME}.lnk")  # the second door, used when the registry entry is refused
DEFAULTS = {"minutes": 3, "enabled": True, "we_dir": "", "startup": False,
            # 'auto' drives Wallpaper Engine when it is found and Windows' own wallpaper when it is not;
            # 'engine' and 'windows' force one or the other
            "wallpaper_driver": "auto",
            "display": "all", "restore_windows": False, "auto_pause": True,
            "dark_mode": True, "theme": "dark", "hide_icons": True, "taskbar_while_black": False,
            # 'theme' is the choice from 1.7.0 on; 'dark_mode' is what the chosen theme says about itself, kept so
            # that settings from an older version still mean something
            "sleep_enabled": False, "sleep_minutes": 10, "extra_programs": [],
            "taskbar_clear": False, "taskbar_opacity": 0, "ui_scale": 100, "window_size": None,
            "taskbar_fade": False, "taskbar_fade_level": 30,
            "restore_mode": "auto", "restore_choice": None,
            "fade_enabled": False, "fade_seconds": 3, "call_pause": True, "media_pause": True,
            "schedule_enabled": False, "schedule_mode": "different", "schedule_start": "22:00",
            "schedule_end": "07:00", "schedule_minutes": 5, "black_all_screens": False,
            # updates: 'seen' is the newest version already mentioned, 'skipped' one you asked not to be told
            # about again, 'pending' is the update handed over to Windows to finish, waiting to be believed
            "update_check": True, "update_seen": "", "update_skipped": "", "update_last": 0,
            "update_pending": None,
            "watch_wallpaper": True,
            "panel_type": "auto",  # from older versions: one panel answer used for every screen
            "display_model": "", "display_model_target": "",
            "black_screen": "", "panel_overrides": {}, "panel_split_note": False, "screen_notes": {},
            "display_models": {}, "display_models_seeded": False,
            "screensaver_saved": None}  # what Windows' own screensaver was set to before this app switched it off


# ---------- log / one copy at a time ----------
LOG_FILE = APP_DIR / "oled_screensaver.log"
SHOW_FLAG = APP_DIR / "show_window.flag"  # a second copy leaves this to ask the first one to show its window
QUIT_FLAG = APP_DIR / "quit.flag"         # the installer/uninstaller leaves this to ask a running copy to close
ERROR_COUNT = 0
_instance_handle = None


def log(msg):
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > 200_000:
            LOG_FILE.write_text("", encoding="utf-8")
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(time.strftime("%Y-%m-%d %H:%M:%S  ") + msg + "\n")
    except OSError:
        pass


def desktop_folder():
    """Where the Desktop actually is: the registry value wins, because it survives OneDrive and a moved
    profile; the usual place is the fallback."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as key:
            value, _ = winreg.QueryValueEx(key, "Desktop")
        path = Path(os.path.expandvars(str(value)))
        if str(path).strip():
            return path
    except OSError:
        pass
    return Path.home() / "Desktop"


def save_log_copy(dest=None):
    """A dated copy of the log file, so the person asking for help has a file to attach without being told to
    find %APPDATA% first. Returns where it was written; falls back to the app's own folder when the Desktop
    cannot be written to."""
    if not LOG_FILE.exists():
        LOG_FILE.write_text("", encoding="utf-8")
    name = f"oled-screensaver-log-{time.strftime('%Y-%m-%d %H-%M-%S')}.log"
    for folder in (dest, desktop_folder(), APP_DIR):
        if folder is None:
            continue
        try:
            folder.mkdir(parents=True, exist_ok=True)
            copy = folder / name
            shutil.copyfile(LOG_FILE, copy)
            return copy
        except OSError:
            continue
    raise OSError("nowhere to write the log copy")


def log_error(where):
    """Record the exception that is being handled right now."""
    global ERROR_COUNT
    ERROR_COUNT += 1
    log(f"ERROR in {where}:\n" + traceback.format_exc())


def _open_instance_mutex():
    """(handle, already_existed) for this app's named mutex."""
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, "Local\\OLEDScreensaverByDelay")
    return handle, ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS


def acquire_single_instance():
    """True if this is the only copy running (the lock is held until the program exits)."""
    global _instance_handle
    try:
        handle, already = _open_instance_mutex()
    except Exception:
        return True  # if the check itself fails, never stop the app from starting
    if already:
        return False
    _instance_handle = handle
    return True


def remove_flag(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def instance_running():
    """True if another copy is running right now (without taking the lock ourselves)."""
    try:
        handle, already = _open_instance_mutex()
        if handle:
            kernel32.CloseHandle(handle)
        return already
    except Exception:
        return False


# ---------- settings ----------
def load_settings():
    for path in (SETTINGS_FILE, OLD_SETTINGS if FROZEN else None):  # exe adopts settings from the old install
        if path is None:
            continue
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        settings = {**DEFAULTS, **saved}
        if "theme" not in saved and "dark_mode" in saved:  # 1.7.0: the Dark mode tick became a choice of theme
            settings["theme"] = "light" if saved["dark_mode"] is False else "dark"
            log(f"the Dark mode tick became the {THEMES[settings['theme']]['name']} theme")
        return settings
    return dict(DEFAULTS)


def save_settings(s):
    SETTINGS_FILE.write_text(json.dumps(s, indent=2), encoding="utf-8")


PORTABLE_SKIP = {"we_dir", "window_size", "display", "restore_choice", "restore_mode", "display_model",
                 "display_model_target", "black_screen", "panel_overrides", "panel_split_note",
                 "display_models", "screensaver_saved", "screen_notes"}  # specific to one PC
RANGES = {"minutes": (1, 10), "sleep_minutes": (1, 240), "ui_scale": (70, 200), "taskbar_opacity": (0, 100),
          "taskbar_fade_level": (5, 100), "fade_seconds": (1, 10), "schedule_minutes": (1, 60)}
CHOICES = {"schedule_mode": ("different", "only"), "panel_type": ("auto", "oled", "lcd")}


def clean_settings(data):
    """Keep only known settings that have the right type and a sensible value. Returns (clean, skipped_count)."""
    clean, skipped = {}, 0
    if not isinstance(data, dict):
        return clean, 1
    for key, value in data.items():
        if key not in DEFAULTS or key in PORTABLE_SKIP:
            skipped += 1
            continue
        default = DEFAULTS[key]
        if isinstance(default, bool):
            ok = isinstance(value, bool)
        elif isinstance(default, int):
            ok = isinstance(value, (int, float)) and not isinstance(value, bool)
            if ok:
                value = int(value)
                if key in RANGES:
                    value = max(RANGES[key][0], min(RANGES[key][1], value))
        elif isinstance(default, str):
            ok = isinstance(value, str)
            if ok and key in CHOICES and value not in CHOICES[key]:
                ok = False
            if ok and key in ("schedule_start", "schedule_end") and parse_hhmm(value) is None:
                ok = False
            if ok and key == "theme" and value not in THEMES:
                ok = False  # a theme name that does not exist would leave the window with no colours
        elif isinstance(default, list):
            ok = isinstance(value, list) and all(isinstance(v, str) for v in value)
        else:
            ok = value is None or isinstance(value, (list, dict))
        if ok:
            clean[key] = value
        else:
            skipped += 1
    return clean, skipped


def startup_command(exe=None):
    """The command Windows runs at logon for this copy of the app, or for the copy at `exe` if one is given."""
    if exe:
        return f'"{exe}" --minimized'
    if FROZEN:
        return f'"{sys.executable}" --minimized'
    pyw = Path(sys.executable).with_name("pythonw.exe")
    pyw = pyw if pyw.exists() else Path(sys.executable)
    return f'"{pyw}" "{Path(__file__).resolve()}" --minimized'


def _our_startup_commands():
    """The logon commands that count as belonging to this app: this copy's, and the installed copy's as well.
    Needed because the .py, the .exe you double-clicked and the installed .exe are three different paths, and each
    must recognise the others' entry instead of calling it someone else's."""
    commands = {startup_command().strip().lower()}
    installed = INSTALL_DIR / f"{APP_NAME}.exe"
    if installed.exists():
        commands.add(startup_command(installed).strip().lower())
    return commands


LAST_STARTUP_ERROR = None  # the Windows error from the last attempt to register at logon, if it failed


def _startup_link_is_ours():
    """Does the Startup-folder shortcut belong to this app? A .lnk keeps its target as plain text inside, so
    that is enough to tell ours from one an older or other copy left behind."""
    try:
        inside = STARTUP_LNK.read_bytes().decode("latin-1", "ignore").lower()
    except OSError:
        return False
    return f"{APP_NAME.lower()}.exe" in inside or "idle_black_app.py" in inside


def remove_startup_leftovers():
    """Clear away what older versions of this app used for autostart: a shortcut, then a script, in the Startup
    folder. Neither is used any more, and a leftover would look to you (and to antivirus software) like this app
    still starts that way."""
    try:
        if _startup_link_is_ours():
            STARTUP_LNK.unlink()
            log("removed an old Startup folder shortcut - autostart is the registry entry now")
    except OSError:
        log_error("removing the old Startup folder shortcut")
    try:
        STARTUP_VBS.unlink(missing_ok=True)
    except OSError:
        pass  # antivirus software can make that file read-only; the registry entry is what starts the app


def startup_is_on():
    """True when this app is registered to start with Windows: one value in the user's Run key."""
    return bool(_run_value().strip())


def startup_how():
    """Which door logon comes in through, for the health check and the log."""
    value = _run_value().strip().lower()
    if value and any(command in value for command in _our_startup_commands()):
        return "registry entry"
    if value:
        return f"another program's entry ({value[:60]})"
    return ""


def _run_value():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            return str(winreg.QueryValueEx(key, RUN_VALUE)[0])
    except OSError:
        return ""


def set_startup(enabled, command=None):
    """Start with Windows is one value in the user's Run key, and nothing else is tried.

    A script in the Startup folder is removed as malware; spawning wscript to make a shortcut there can hang
    for half a minute while antivirus software holds it; and hand-made shortcuts or scheduled tasks that work
    around an antivirus block are what malware does. So when Windows refuses the value, the app says so."""
    global LAST_STARTUP_ERROR
    LAST_STARTUP_ERROR = None
    remove_startup_leftovers()
    if enabled:
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                winreg.SetValueEx(key, RUN_VALUE, 0, winreg.REG_SZ, command or startup_command())
            return
        except OSError as e:
            LAST_STARTUP_ERROR = e.winerror
            log(f"Windows refused the autostart entry (error {e.winerror}) - this is what antivirus software does")
            return
    # Running the .py while the .exe is installed (or the other way round) must not switch off the other
    # copy's autostart: only remove an entry that points at one of us.
    current = _run_value()
    if current:
        try:
            if current.strip().lower() in _our_startup_commands():
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0,
                                    winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, RUN_VALUE)
            else:
                log(f"left the autostart entry alone - it launches {current[:120]}, not this app")
        except OSError:
            pass


def startup_note():
    """The line shown under the 'Start with Windows' box when the box says one thing and Windows another."""
    if LAST_STARTUP_ERROR == 5:
        return ("Windows refused it (Access denied) - your antivirus is blocking the start-up entry. Allow "
                "this program in its protection history, then untick and tick this box.")
    return "Not registered with Windows. Untick and tick this box to try again."


# ---------- idle detection ----------
class LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def idle_seconds():
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info))
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0


# ---------- the gamepad: input Windows' own idle clock does not see ----------
# GetLastInputInfo covers keyboard and mouse only, so a controller in use looks like nobody home - a cutscene
# watched on a pad ended mid-scene. XInput is a plain DLL call, no COM, so polling it every tick is safe; if
# the DLL is not there (very old Windows without DirectX) the whole section quietly goes away and the mouse
# and keyboard still work.

class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [("wButtons", wintypes.WORD),
                ("bLeftTrigger", wintypes.BYTE),
                ("bRightTrigger", wintypes.BYTE),
                ("sThumbLX", wintypes.SHORT),
                ("sThumbLY", wintypes.SHORT),
                ("sThumbRX", wintypes.SHORT),
                ("sThumbRY", wintypes.SHORT)]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [("dwPacketNumber", wintypes.DWORD), ("Gamepad", XINPUT_GAMEPAD)]


GAMEPAD_STICK_RANGE = 4000  # about 12% of a stick's 32767: beyond it is a move, under it is noise
GAMEPAD_TRIGGER_RANGE = 40  # out of 255: a hand resting near a trigger is not playing
_xinput_dll = None
_xinput_tried = False
_stick_rest = {}  # slot -> where each stick last sat still, so a pad leaning on something is not play


def _xinput():
    global _xinput_dll, _xinput_tried
    if not _xinput_tried:
        _xinput_tried = True
        for name in ("xinput1_4.dll", "xinput1_3.dll"):
            try:
                _xinput_dll = ctypes.WinDLL(name)
                break
            except OSError:
                continue
    return _xinput_dll


def _stick_busy(sticks, rest):
    """A stick away from where it last sat still is someone working it. Sitting still, the resting place drifts
    with it, so a pad resting tilted on a desk is not taken for play; away from it, the old resting place is
    kept, so holding a stick keeps counting. Returns (busy, the new resting place)."""
    if rest is None:
        return False, sticks
    moved = any(abs(v - b) > GAMEPAD_STICK_RANGE for v, b in zip(sticks, rest))
    return moved, (rest if moved else sticks)


def gamepad_active():
    """True if a controller is being worked right now: a button held, a trigger pulled, or a stick moved from
    where it last sat still."""
    dll = _xinput()
    if dll is None:
        return False
    try:
        state = XINPUT_STATE()
        for slot in range(4):
            if dll.XInputGetState(slot, ctypes.byref(state)) != 0:  # 0 is ERROR_SUCCESS
                continue
            pad = state.Gamepad
            sticks = (pad.sThumbLX, pad.sThumbLY, pad.sThumbRX, pad.sThumbRY)
            busy, _stick_rest[slot] = _stick_busy(sticks, _stick_rest.get(slot))
            if busy or pad.wButtons or pad.bLeftTrigger > GAMEPAD_TRIGGER_RANGE \
                    or pad.bRightTrigger > GAMEPAD_TRIGGER_RANGE:
                return True
        return False
    except Exception:  # a question about a gamepad must never be the reason the app falls over
        return False


def away_seconds():
    """Seconds since this app last saw anyone at the PC: the mouse, the keyboard - and a gamepad being worked,
    which Windows' own idle clock does not see."""
    idle = idle_seconds()
    return 0.0 if gamepad_active() else idle


# ---------- Windows' own screensaver ----------
# Windows starts its own screensaver on the same "nobody has touched anything" clock this app uses, and it draws
# over the top of the black wallpaper - so the panel goes back to showing a picture, and the screensavers that hold
# a still image, a logo or a clock in one corner are worse for an OLED than no screensaver at all. Nothing here is
# clever: these are the same values the Settings panel writes, in the same place.
SCREENSAVER_KEY = r"Control Panel\Desktop"
SCREENSAVER_POLICY_KEY = r"Software\Policies\Microsoft\Windows\Control Panel\Desktop"
STILL_SCREENSAVERS = ("logon", "photoscreensaver")  # a picture or photo held still, usually with a clock


def _screensaver_values(key_path):
    """What one registry place says about Windows' own screensaver: found, the raw on/off value, the .scr, minutes."""
    found, active, exe, minutes = False, None, "", 0
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path) as key:
            found = True
            try:
                active = str(winreg.QueryValueEx(key, "ScreenSaveActive")[0]).strip()
            except OSError:
                pass
            try:
                exe = str(winreg.QueryValueEx(key, "SCRNSAVE.EXE")[0]).strip()
            except OSError:
                pass
            try:
                minutes = max(0, int(str(winreg.QueryValueEx(key, "ScreenSaveTimeOut")[0]).strip()) // 60)
            except (OSError, ValueError):
                pass
    except OSError:
        pass
    return {"found": found, "active": active, "exe": exe, "minutes": minutes}


def windows_screensaver():
    """What Windows says about its own screensaver: whether the switch is on, whether a screensaver is actually
    chosen (Settings shows "(None)" when it is not), which one, after how long, and whether an administrator's
    policy chose it, which this app cannot change. A screensaver only starts when one is chosen and the switch is
    not explicitly off, so 'switched on' on its own does not mean anything covers the black screen."""
    mine = _screensaver_values(SCREENSAVER_KEY)
    held = _screensaver_values(SCREENSAVER_POLICY_KEY)
    # a policy outranks what you picked yourself, if it says anything about the screensaver at all
    policy = held["found"] and (held["active"] is not None or bool(held["exe"]))
    chosen = held if policy else mine
    stem = Path(chosen["exe"]).stem if chosen["exe"] else ""
    on = chosen["active"] != "0" and bool(chosen["exe"])
    return {"switched": chosen["active"] == "1", "chosen": bool(chosen["exe"]), "runs": on, "exe": chosen["exe"],
            "name": stem.replace("_", " ").strip(), "minutes": chosen["minutes"], "policy": bool(policy),
            "active": chosen["active"], "still": stem.lower() in STILL_SCREENSAVERS}


def screensaver_verdict(state=None):
    """Windows' own screensaver, judged: whether it will really come on top of the black screen, whether that is
    worth a warning, and the one sentence that says so. Named after panel_verdict, doing the same job."""
    st = state or windows_screensaver()
    if st["runs"]:
        which = st["name"] or "one you set in Windows"
        after = f" after {st['minutes']} minute{'s' if st['minutes'] != 1 else ''}" if st["minutes"] else ""
        held = " An administrator set it by policy, so this app cannot switch it off." if st["policy"] else ""
        if st["still"]:
            text = (f"Windows' own screensaver ({which}{after}) puts a still picture over the black screen - the "
                    f"opposite of what this app is for.{held}")
        else:
            text = (f"Windows' own screensaver ({which}{after}) starts on top of the black screen, so the panel "
                    f"shows that instead of black.{held}")
        return {"runs": True, "warn": True, "text": text, "state": st}
    if st["switched"] and not st["chosen"]:
        return {"runs": False, "warn": False, "state": st,
                "text": "Windows' own screensaver is set to on, but no screensaver is chosen, so nothing comes on "
                        "top of the black screen"}
    return {"runs": False, "warn": False, "state": st,
            "text": "Windows' own screensaver is off, so nothing is going on top of the black screen"}


def _screensaver_notice():
    """WM_SETTINGCHANGE to every window, so Windows takes the new value up without a sign-out."""
    try:
        user32.SendMessageTimeoutW.argtypes = [wintypes.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_wchar_p,
                                              ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_size_t)]
        user32.SendMessageTimeoutW(wintypes.HWND(0xFFFF), 0x1A, 0, "ScreenSaveActive", 0x0002, 3000, None)
    except Exception:
        log_error("telling Windows the screensaver changed")


def set_windows_screensaver(active="1"):
    """Set Windows' own screensaver to on ("1") or off ("0"), or remove the value entirely ("") - the same thing
    the Settings panel does. The .scr name is left where it is, so switching it back on gives the same one.
    Returns what Windows says the setting is now, or None if it refused the write."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, SCREENSAVER_KEY, 0,
                            winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
            if active:
                winreg.SetValueEx(key, "ScreenSaveActive", 0, winreg.REG_SZ, str(active))
            else:
                try:
                    winreg.DeleteValue(key, "ScreenSaveActive")
                except OSError:
                    pass
    except OSError:
        log_error(f"setting Windows' own screensaver to {active!r}")
        return None
    _screensaver_notice()
    log(f"Windows' own screensaver set to {active or '(removed)'} by this app")
    return _screensaver_values(SCREENSAVER_KEY)  # read it back rather than trusting the write


# ---------- what Windows is doing to this session (lock, sleep, screens coming and going) ----------
# The app used to find all of this out from its own timer, which meant up to ten seconds of a taskbar that Windows
# had already painted solid again, and no way at all to know the screen was locked.
WM_POWERBROADCAST, WM_DISPLAYCHANGE, WM_WTSSESSION_CHANGE = 0x0218, 0x007E, 0x02B1
WTS_SESSION_LOCK, WTS_SESSION_UNLOCK = 0x0007, 0x0008
PBT_APMSUSPEND, PBT_APMRESUMECRITICAL, PBT_APMRESUMESUSPEND, PBT_APMRESUMEAUTOMATIC = 0x0004, 0x0006, 0x0007, 0x0012
LRESULT = ctypes.c_ssize_t
EVENT_WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t)


class EventWindowClass(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", EVENT_WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON)]


def session_desktop():
    """The name of the desktop Windows sends the keyboard and mouse to: 'Default' as usual, 'Winlogon' when the
    workstation is locked. Empty when it cannot be read (a program started outside your own session)."""
    user32.OpenInputDesktop.restype = wintypes.HDESK
    desk = user32.OpenInputDesktop(0, False, 0x0001)  # DESKTOP_READOBJECTS
    if not desk:
        return ""
    try:
        name = ctypes.create_unicode_buffer(64)
        if not user32.GetUserObjectInformationW(desk, 1, name, ctypes.sizeof(name), None):  # 1 = UOI_NAME
            return ""
        return name.value
    finally:
        user32.CloseDesktop(desk)


def session_locked():
    """Is the workstation locked? Only a desktop Windows actually names for locking counts. A program started
    outside your session sees a window station of its own with some other name, and that is not the same as your
    screen being locked - guessing from 'anything but Default' would leave the app waiting for a unlock that
    already happened."""
    return session_desktop().lower().startswith("winlogon")


def watch_windows_events(on_event):
    """Call on_event(name) with 'lock', 'unlock', 'sleep', 'resume' or 'displays' when Windows does it.

    Those notices are only ever sent to a window, so this makes a window: top-level (that is how power and display
    changes reach you) but never shown, off screen, a tool window that cannot be activated - so it stays out of the
    taskbar, out of Alt+Tab and out of your sight. It runs on its own thread with its own message loop, and hands
    the news over through the callback, which is why the caller passes a queue."""

    def loop():
        user32_w = ctypes.WinDLL("user32", use_last_error=True)  # prototypes set below, so the shared handle is left
        kernel32_w = ctypes.WinDLL("kernel32")                   # alone with the prototypes the rest of the app uses
        user32_w.DefWindowProcW.restype = LRESULT
        user32_w.DefWindowProcW.argtypes = [wintypes.HWND, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t]
        user32_w.RegisterClassExW.restype = wintypes.ATOM
        user32_w.RegisterClassExW.argtypes = [wintypes.LPCVOID]
        user32_w.CreateWindowExW.restype = wintypes.HWND
        user32_w.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                             ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                             wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPCVOID]
        user32_w.GetMessageW.restype = ctypes.c_int
        user32_w.GetMessageW.argtypes = [wintypes.LPMSG, wintypes.HWND, ctypes.c_uint, ctypes.c_uint]

        def handle(_hwnd, message, wparam, lparam):
            try:
                if message == WM_WTSSESSION_CHANGE:
                    if wparam == WTS_SESSION_LOCK:
                        on_event("lock")
                    elif wparam == WTS_SESSION_UNLOCK:
                        on_event("unlock")
                elif message == WM_POWERBROADCAST:
                    if wparam == PBT_APMSUSPEND:
                        on_event("sleep")
                    elif wparam in (PBT_APMRESUMEAUTOMATIC, PBT_APMRESUMESUSPEND, PBT_APMRESUMECRITICAL):
                        on_event("resume")
                elif message == WM_DISPLAYCHANGE:
                    on_event("displays")
            except Exception:
                log_error("a Windows event")
            return user32_w.DefWindowProcW(_hwnd, message, wparam, lparam)

        proc = EVENT_WNDPROC(handle)  # must stay referenced for as long as the window exists
        instance = kernel32_w.GetModuleHandleW(None)
        class_name = "OLEDScreensaverSessionWatch"
        record = EventWindowClass(ctypes.sizeof(EventWindowClass), 0, proc, 0, 0, instance, None, None, None, None,
                                  class_name, None)
        if not user32_w.RegisterClassExW(ctypes.byref(record)):
            log("can't watch for Windows events - Windows refused the window class")
            return
        # WS_POPUP, WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE, 0x0 at -32000 and never shown: a listener, not a window
        hwnd = user32_w.CreateWindowExW(0x00000080 | 0x08000000, class_name, "OLED Screensaver", 0x80000000,
                                        -32000, -32000, 0, 0, None, None, instance, None)
        if not hwnd:
            log("can't watch for Windows events - Windows refused the listener window")
            return
        try:
            wtsapi32 = ctypes.WinDLL("wtsapi32", use_last_error=True)
            wtsapi32.WTSRegisterSessionNotification.argtypes = [wintypes.HWND, wintypes.DWORD]
            if not wtsapi32.WTSRegisterSessionNotification(hwnd, 0):  # 0 = this session only
                log("can't watch for screen lock and unlock - only sleep and screen changes will be noticed")
        except OSError:
            log("can't watch for screen lock and unlock - only sleep and screen changes will be noticed")
        message = wintypes.MSG()
        while user32_w.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32_w.TranslateMessage(ctypes.byref(message))
            user32_w.DispatchMessageW(ctypes.byref(message))

    threading.Thread(target=loop, name="windows-events", daemon=True).start()


# ---------- Wallpaper Engine helpers ----------
def find_we_dir(custom=""):
    candidates = [Path(custom)] if custom else []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as k:
            candidates.append(Path(winreg.QueryValueEx(k, "SteamPath")[0]) / "steamapps/common/wallpaper_engine")
    except OSError:
        pass
    candidates += [Path(r"C:\Program Files (x86)\Steam\steamapps\common\wallpaper_engine"),
                   Path(r"C:\Program Files\Steam\steamapps\common\wallpaper_engine")]
    for c in candidates:
        if (c / "wallpaper64.exe").exists() or (c / "wallpaper32.exe").exists():
            return c
    return None


WE_STORE_PAGE = "steam://store/431960"
WE_SITE = "https://www.wallpaperengine.io/"


def steam_installed():
    """True if Steam is on this PC: from the Valve\\Steam registry key under either view of the machine key, or
    from the two folders it usually lives in."""
    try:
        import winreg
        for root, extra in ((winreg.HKEY_CURRENT_USER, 0),
                            (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY)):
            with winreg.OpenKey(root, r"Software\Valve\Steam", 0, winreg.KEY_READ | extra) as k:
                winreg.QueryValueEx(k, "SteamPath")
                return True
    except OSError:
        pass
    return (Path(r"C:\Program Files (x86)\Steam\steam.exe").exists()
            or Path(r"C:\Program Files\Steam\steam.exe").exists())


def we_store_page():
    """The one click that installs Wallpaper Engine: its Steam page when Steam is on this PC, the maker's site
    when it is not. A paid Steam app cannot be installed by a script, so this is the honest maximum: the right
    page, opened, and a human's one click."""
    return WE_STORE_PAGE if steam_installed() else WE_SITE


def we_exe(we_dir):
    """The Wallpaper Engine program to ask: the one matching the instance that is running now first, if there is
    one, then the other. Wallpaper Engine's own notes say to send the command to the program that matches the
    running instance, and asking the other one is a question mark this app would rather not carry."""
    running = running_exe_names()
    order = [n for n in ("wallpaper64.exe", "wallpaper32.exe") if n in running]
    order += [n for n in ("wallpaper64.exe", "wallpaper32.exe") if n not in order]
    for name in order:
        if (we_dir / name).exists():
            return we_dir / name
    return None


def write_png(path, w=160, h=90):
    raw = (b"\x00" + b"\x00\x00\x00" * w) * h

    def chunk(tag, data):
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def ensure_black_project(we_dir):
    folder = we_dir / "projects" / "myprojects" / BLACK_NAME
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / "black.png").exists():
        write_png(folder / "black.png")
    project = folder / "project.json"
    if not project.exists():
        project.write_text(json.dumps({"file": "black.png", "preview": "black.png", "title": "Idle Black",
                                       "type": "image", "description": "Used by Idle Black", "tags": []}),
                           encoding="utf-8")
    return project


def _find_key(obj, key):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == key:
                yield v
            else:
                yield from _find_key(v, key)
    elif isinstance(obj, list):
        for item in obj:
            yield from _find_key(item, key)


def wallpaper_title(we_dir, file):
    """The wallpaper's display name, read from its project.json."""
    try:
        p = Path(str(file))
        for cand in ([p] if p.is_absolute() else [we_dir / p, we_dir / "projects" / p]):
            if cand.is_file() and cand.name.lower() != "project.json":
                cand = cand.with_name("project.json")  # e.g. scene.pkg or index.html -> the project.json beside it
            if cand.exists():
                title = json.loads(cand.read_text(encoding="utf-8-sig")).get("title")
                return title or cand.parent.name
    except (OSError, ValueError, AttributeError):
        pass
    return Path(str(file)).parent.name or str(file)


def selector_args(selector):
    """Command-line arguments that pick a screen: a location id, a monitor number, or nothing (the main screen)."""
    if isinstance(selector, str):
        return ["-location", selector]
    if selector is not None:
        return ["-monitor", str(selector)]
    return []


def get_current_wallpaper(exe, timeout=4, selector=None):
    """Ask Wallpaper Engine itself which wallpaper is on the main screen (its 'getWallpaper' command).
    Far more reliable than its config.json, which can be out of date. Returns a path or None."""
    try:
        result = subprocess.run([str(exe), "-control", "getWallpaper"] + selector_args(selector),
                                capture_output=True, timeout=timeout,
                                creationflags=0x08000000)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    raw = result.stdout or b""
    if b"\x00" in raw:
        text = raw.decode("utf-16-le", errors="ignore")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode(locale.getpreferredencoding(False), errors="ignore")
    for line in reversed(text.splitlines()):
        line = line.strip().strip('"').strip()
        if line and Path(line).exists():
            return line
    return None


def normalize_wallpaper_path(path):
    """Prefer the wallpaper's project.json (keeps its settings) over a bare scene.pkg / index.html."""
    p = Path(str(path))
    if p.name.lower() != "project.json" and (p.parent / "project.json").exists():
        return str(p.parent / "project.json")
    return str(p)


def read_entries(we_dir):
    """Wallpapers Wallpaper Engine says are selected: [{section, key, file, title, raw}, ...].
    Your own Windows user's section is used first, so stale sections from other profiles are ignored."""
    cfg = json.loads((we_dir / "config.json").read_text(encoding="utf-8-sig"))
    me = os.environ.get("USERNAME", "").lower()
    sections = sorted(cfg.items(), key=lambda kv: kv[0].lower() != me) if isinstance(cfg, dict) else [("", cfg)]
    for name, section in sections:
        entries = []
        for sel in _find_key(section, "selectedwallpapers"):  # the first block is what is showing now; the ones
            if not isinstance(sel, dict):                     # under 'wallpaperconfigrecent' are Wallpaper Engine's
                continue                                      # history, not live screens
            found = []
            if sel.get("file"):
                found.append({"key": "", "file": sel["file"], "raw": sel})
            else:
                for key, entry in sel.items():
                    if isinstance(entry, dict) and entry.get("file"):
                        found.append({"key": str(key), "file": entry["file"], "raw": entry})
            if found:
                entries = found
                break
        if entries:
            for e in entries:
                e["section"] = name
                e["title"] = wallpaper_title(we_dir, e["file"])
            return entries
    return []


def current_wallpapers(we_dir):
    """[[monitor_index or None, project_file], ...] for the selected wallpapers."""
    out = []
    for e in read_entries(we_dir):
        m = re.search(r"(?i)monitor\s*(\d+)$", e["key"])
        out.append([int(m.group(1)) if m else None, e["file"]])
    return out


def open_wallpaper(exe, file, monitor=None):
    cmd = [str(exe), "-control", "openWallpaper", "-file", str(file)] + selector_args(monitor)
    try:
        result = subprocess.run(cmd, check=False, creationflags=0x08000000, capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"FAILED to run {' '.join(cmd)}: {e}")
        raise
    log("ran: " + " ".join(cmd) + f"  -> exit code {result.returncode}")
    return result.returncode


# ---------- native Windows wallpaper: the fallback when there is no Wallpaper Engine ----------
# SystemParametersInfo is the plain Win32 call every wallpaper-changing program uses - no COM, no shell object,
# nothing that can hand back a faulting pointer. The app sets a black picture as the desktop background to go
# black, remembers the picture that was showing, and sets it back on wake. The wallpaper style is left exactly
# as it was, so a person's own wallpaper returns the way they had it.
NATIVE_STATE_FILE = APP_DIR / "saved_native_wallpaper.json"
NATIVE_BLACK_NAME = "native_black.png"
SPI_SETDESKWALLPAPER = 0x0014
SPI_GETDESKWALLPAPER = 0x0073
SPIF_UPDATEINIFILE = 0x0001
SPIF_SENDCHANGE = 0x0002


def native_wallpaper_path():
    """The wallpaper Windows is showing right now - the live answer, not a registry copy that can lag - or ""
    when there is no picture (a solid-colour background counts as none)."""
    try:
        buf = ctypes.create_unicode_buffer(512)
        if ctypes.windll.user32.SystemParametersInfoW(SPI_GETDESKWALLPAPER, 512, buf, 0):
            return buf.value
    except Exception:
        pass
    try:  # the registry copy, should the live call ever refuse
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as key:
            value, _ = winreg.QueryValueEx(key, "Wallpaper")
            return str(value)
    except OSError:
        return ""


def set_native_wallpaper(path):
    """Put `path` on the desktop. Returns whether Windows took it. The style is not touched, so the picture
    returns under whatever fit the person already chose."""
    try:
        return bool(ctypes.windll.user32.SystemParametersInfoW(
            SPI_SETDESKWALLPAPER, 0, ctypes.c_wchar_p(str(path)), SPIF_UPDATEINIFILE | SPIF_SENDCHANGE))
    except Exception:
        return False


def native_black_image():
    """A solid black picture to set as the wallpaper when going black. Made as large as the whole desktop so it
    covers every screen under any wallpaper style; a solid colour saves to a few kilobytes. Created once, kept."""
    path = APP_DIR / NATIVE_BLACK_NAME
    bmp = path.with_suffix(".bmp")  # the no-Pillow fallback
    for candidate in (path, bmp):
        if candidate.exists() and candidate.stat().st_size:
            return str(candidate)
    monitors = list_monitors()
    if monitors:
        left = min(m["x"] for m in monitors)
        top = min(m["y"] for m in monitors)
        width = max(1, min(max(m["x"] + m["w"] for m in monitors) - left, 8192))
        height = max(1, min(max(m["y"] + m["h"] for m in monitors) - top, 8192))
    else:
        width, height = 1920, 1080
    if Image is not None:
        try:
            Image.new("RGB", (width, height), (0, 0, 0)).save(path, "PNG")
            return str(path)
        except Exception:
            pass
    try:  # no Pillow to be seen: a modest solid-black BMP still blacks every screen that is not 'centre'
        _write_black_bmp(bmp, min(width, 1024), min(height, 1024))
        return str(bmp)
    except OSError:
        return None


def _write_black_bmp(path, w, h):
    """A solid black 24-bit BMP, written by hand so native mode never depends on Pillow being importable."""
    row = (w * 3 + 3) // 4 * 4
    pixels = b"\x00" * (row * h)
    file_header = struct.pack("<2sIHHI", b"BM", 54 + len(pixels), 0, 0, 54)
    info_header = struct.pack("<IiiHHIIiiII", 40, w, h, 1, 24, 0, len(pixels), 0, 0, 0, 0)
    with open(path, "wb") as fh:
        fh.write(file_header + info_header + pixels)


# The drop-down on the App tab: which program drives the black screen. 'auto' is the honest default - it uses
# Wallpaper Engine when it is there and Windows' own wallpaper when it is not.
DRIVER_LABELS = ["Auto-detect (Wallpaper Engine first)", "Wallpaper Engine", "Windows wallpaper"]
DRIVER_KEYS = ["auto", "engine", "windows"]


# ---------- which screen a choice means ----------
def windows_screens():
    """Windows' displays in the order Wallpaper Engine numbers its screens: the main (primary) display is its
    screen 1, then the others by their DISPLAYn number. Verified against Wallpaper Engine: -monitor 0 is the
    primary display, -monitor 1 the next one. [{'index': 0, 'device': '\\\\.\\DISPLAY2', 'number': 2,
    'primary': True}, ...]"""
    monitors = sorted(list_monitors(), key=lambda m: (not m["primary"], display_number(m, 99),
                                                      str(m.get("device", ""))))
    return [{"index": i, "device": m["device"], "number": display_number(m, i + 1), "primary": m["primary"]}
            for i, m in enumerate(monitors)]


def we_screen_index(screen):
    """Wallpaper Engine's own number for one of its screens, or None when it has none."""
    if isinstance(screen.get("selector"), int):
        return screen["selector"]
    found = re.search(r"(?i)monitor\s*(\d+)$", str(screen.get("key", "")))
    return int(found.group(1)) if found else None


def screen_choice(saved):
    """The screen a saved 'black_screen' choice means: its Wallpaper Engine number, or None for every screen.
    'main'/'' is Wallpaper Engine's first screen (your main display), 'screen2' its second one; a Windows display
    name ('\\\\.\\DISPLAY2') or an old Wallpaper Engine id ('Monitor1') still means the same screen it did before."""
    text = str(saved or "").strip()
    if text.lower() == "all":
        return None
    screens = windows_screens()
    friendly = re.fullmatch(r"(?i)screen\s*(\d+)", text)
    if friendly:
        return int(friendly.group(1)) - 1
    engine = re.fullmatch(r"(?i)monitor\s*(\d+)", text)
    if engine:
        return int(engine.group(1))
    for screen in screens:  # saved as one of Windows' display names
        if screen["device"].lower() == text.lower():
            return screen["index"]
    found = re.search(r"(?i)DISPLAY(\d+)", text)
    if found:
        wanted = int(found.group(1))
        for screen in screens:
            if screen["number"] == wanted:
                return screen["index"]
    return 0


def screen_choice_label(saved):
    """'Screen 2: ASUS XG27ACDMS (Display 2, main display)' - the screen a choice points at, named after the
    monitor that is really on it, so a wrong guess is easy to spot."""
    names = {}
    try:
        for info in read_display_edids():
            names[str(info.get("gdi", "")).lower()] = display_title(info)
    except Exception:
        log_error("reading the monitors")
    index = screen_choice(saved)
    for screen in windows_screens():
        if screen["index"] == index:
            name = names.get(screen["device"].lower(), "")
            label = f"Screen {index + 1}" + (f": {name}" if name else f": {screen['device']}")
            return label + f" (Display {screen['number']}" + (", main display)" if screen["primary"] else ")")
    return f"Screen {index + 1}"


# ---------- window / monitor helpers ----------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT), ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD), ("szDevice", wintypes.WCHAR * 32)]


WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
MONITORENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HANDLE, wintypes.HDC,
                                     ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), MONITORENUMPROC, wintypes.LPARAM]
user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HANDLE
user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFOEXW)]
user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetWindow.restype = wintypes.HWND
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsWindow.argtypes = [wintypes.HWND]
user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
user32.ShowWindowAsync.argtypes = [wintypes.HWND, ctypes.c_int]
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                ctypes.POINTER(wintypes.DWORD)]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]

SKIP_CLASSES = {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
SKIP_EXES = {"wallpaper32.exe", "wallpaper64.exe", "ui32.exe", "webwallpaper32.exe", "webwallpaper64.exe"}


def list_monitors():
    result = []

    def cb(hmon, hdc, rect, lparam):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(info)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            result.append({"handle": hmon, "device": info.szDevice, "w": r.right - r.left,
                           "h": r.bottom - r.top, "primary": bool(info.dwFlags & 1), "x": r.left, "y": r.top})
        return True

    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    return result


# DEVMODEW is the block Windows fills with a screen's current mode. The device and form names are wide characters,
# so they are 64 bytes each, and the fields run on in order - dmPelsWidth lands at byte 172, which is where Windows
# puts it (checked against two real screens). The trailing fields are kept so the block is the whole structure and
# nothing can be written past its end; only the pixel size and the refresh rate below are ever read.
class DEVMODEW(ctypes.Structure):
    _fields_ = [("dmDeviceName", ctypes.c_wchar * 32), ("dmSpecVersion", ctypes.c_ushort),
                ("dmDriverVersion", ctypes.c_ushort), ("dmSize", ctypes.c_ushort), ("dmDriverExtra", ctypes.c_ushort),
                ("dmFields", ctypes.c_uint), ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
                ("dmDisplayOrientation", ctypes.c_uint), ("dmDisplayFixedOutput", ctypes.c_uint),
                ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short), ("dmYResolution", ctypes.c_short),
                ("dmTTOption", ctypes.c_short), ("dmCollate", ctypes.c_short), ("dmFormName", ctypes.c_wchar * 32),
                ("dmLogPixels", ctypes.c_ushort), ("dmBitsPerPel", ctypes.c_uint), ("dmPelsWidth", ctypes.c_uint),
                ("dmPelsHeight", ctypes.c_uint), ("dmDisplayFlags", ctypes.c_uint),
                ("dmDisplayFrequency", ctypes.c_uint), ("dmICMMethod", ctypes.c_uint), ("dmICMIntent", ctypes.c_uint),
                ("dmMediaType", ctypes.c_uint), ("dmDitherType", ctypes.c_uint), ("dmReserved1", ctypes.c_uint),
                ("dmReserved2", ctypes.c_uint), ("dmPanningWidth", ctypes.c_uint), ("dmPanningHeight", ctypes.c_uint)]


user32.EnumDisplaySettingsW.argtypes = [wintypes.LPCWSTR, ctypes.c_uint, ctypes.POINTER(DEVMODEW)]
user32.EnumDisplaySettingsW.restype = wintypes.BOOL
ENUM_CURRENT_SETTINGS = 0xFFFFFFFF  # -1 as an unsigned: the mode Windows is running right now


def current_mode(device):
    """(width, height, refresh Hz) of the mode Windows is actually running on one screen, or None if it can't say.
    This is what the screen is doing now - not what the monitor is capable of, which is what EDID says."""
    if not device:
        return None
    mode = DEVMODEW()
    mode.dmSize = ctypes.sizeof(mode)
    if not user32.EnumDisplaySettingsW(device, ENUM_CURRENT_SETTINGS, ctypes.byref(mode)):
        return None
    width, height, hz = int(mode.dmPelsWidth), int(mode.dmPelsHeight), int(mode.dmDisplayFrequency)
    if not width or not height:
        return None
    return width, height, hz or None


def screen_modes(device):
    """Every mode Windows offers for one screen, as [(width, height, hz), ...]. Worked out by asking Windows for
    them one after another, because a monitor's own EDID does not always describe what the panel can really do - one
    real OLED here lists a 1080p mode first and runs above the refresh its EDID claims. Bounded, so a driver that
    misbehaves cannot make this loop forever."""
    if not device:
        return []
    modes, mode = [], DEVMODEW()
    # Windows lists the modes smallest-first, so the big ones sit near the end: a real 1440p screen here had over
    # six hundred. The cap only stops a driver that never says 'that is all'; the loop ends when Windows runs out.
    for index in range(2000):
        mode.dmSize = ctypes.sizeof(mode)
        if not user32.EnumDisplaySettingsW(device, index, ctypes.byref(mode)):
            break
        if mode.dmDisplayFlags & 1:  # interlaced: not something a desktop wants
            continue
        width, height, hz = int(mode.dmPelsWidth), int(mode.dmPelsHeight), int(mode.dmDisplayFrequency)
        if width and height:
            modes.append((width, height, hz or 0))
    return modes


def mode_verdict(device):
    """How Windows is driving one screen, set against what it could drive: the sentences to show after the card's
    line saying what is running now, empty when nothing is worth saying. Both ceilings come from Windows' own mode
    list for the screen, never from the monitor's EDID - one real OLED here does not even list its own resolution."""
    current = current_mode(device)
    modes = screen_modes(device)
    if not current or not modes:
        return []
    width, height, hz = current
    lines = []
    big_w, big_h = max(((m[0], m[1]) for m in modes), key=lambda wh: wh[0] * wh[1])
    if width * height < big_w * big_h:
        lines.append(f"But this screen can go up to {big_w}x{big_h}.")
    at_this_size = [m[2] for m in modes if m[0] == width and m[1] == height]
    top = max(at_this_size) if at_this_size else 0
    if hz and top and hz < top:
        lines.append(f"And at {width}x{height} it can go up to {top} Hz - Windows has it set to {hz} Hz.")
    return lines


def open_display_settings():
    """Open Windows' own 'Display' settings page, where the resolution and refresh rate are chosen."""
    try:
        os.startfile("ms-settings:display")
        return True
    except OSError:
        return False


# How many lit hours before this app suggests running an OLED panel's pixel-clean cycle. A round guide, not a
# manufacturer's figure: the reminder tells the person to check their own manual, because panels differ.
REST_REMINDER_HOURS = 250

# How often the tray reminder repeats while a screen stays past its guide: once at the threshold, then weekly.
# The memory of the last notice lives in the stats file, so a restart does not re-notify.
REMINDER_SPACING_SECONDS = 7 * 24 * 3600

# The burn-in check, as (colour, seconds): full white to spot dark spots, mid grey to see unevenness, and the
# primaries to show ghosts of anything static left in one colour. No black field: on an OLED black is the pixels
# switched off, and what it would show is caught by the other fields. Kept as data so a test can read it without
# flashing anybody's screen.
TEST_PATTERN = (("white", 3.0), ("grey", 3.0), ("red", 3.0), ("green", 3.0), ("blue", 3.0))

# The dead-pixel check, as (colour, seconds): every primary in turn, then white. A dead pixel stays black in all
# of them; a stuck pixel stays lit in one colour, so it shows against every field it does not match. No black
# field either: on an OLED that is the pixels off, and every stuck colour shows against the primaries anyway.
DEAD_PIXEL_PATTERN = (("red", 2.0), ("green", 2.0), ("blue", 2.0), ("white", 2.0))

# Fixed colours for the panel checks, whatever the theme is: a test has to show true white, true grey and true
# primaries, or it is not testing anything. The theme table is for the interface, not for this.
PATTERN_COLORS = {"white": "#ffffff", "grey": "#808080",
                  "red": "#ff0000", "green": "#00ff00", "blue": "#0000ff"}


def test_pattern_plan():
    """What 'Check my panel for burn-in' shows, in order: [(colour, seconds), ...]."""
    return list(TEST_PATTERN)


def dead_pixel_plan():
    """What 'Look for dead pixels' shows, in order: [(colour, seconds), ...]."""
    return list(DEAD_PIXEL_PATTERN)


# The greyscale banding check: uniform grey fields from dark to light, a few seconds each. WOLED panels can show
# faint horizontal bands or patches in such a field; the others usually do not, but looking costs nothing.
GREY_PATTERN = ((0.04, 2.0), (0.10, 2.0), (0.20, 2.0), (0.35, 2.0), (0.55, 2.0), (0.75, 2.0), (0.92, 2.0))


def grey_pattern_plan():
    """What 'Check for greyscale banding' shows, in order: [(grey level 0-1, seconds), ...]."""
    return list(GREY_PATTERN)


def level_to_grey(level):
    """A grey level between 0 and 1 as the #rrggbb a window can be set to."""
    step = max(0, min(255, int(round(level * 255))))
    return f"#{step:02x}{step:02x}{step:02x}"


def screen_number_plans():
    """Where each screen's number goes when 'Show screen numbers' is pressed: [(display number, x, y, width, height,
    primary), ...], straight from Windows' list of monitors, so the number lands on the screen it names."""
    return [(display_number(m, 0), m["x"], m["y"], m["w"], m["h"], bool(m["primary"])) for m in list_monitors()]


def display_number(m, fallback):
    """Windows' own number for a display - the n in DISPLAYn, which Settings shows as 'Display n'."""
    match = re.search(r"(?i)DISPLAY(\d+)", str(m.get("device", "")))
    return int(match.group(1)) if match else fallback


def monitor_label(m, number, name=""):
    shown = f"Display {number}: " + (f"{name}, " if name else "") + f"{m['w']}x{m['h']}"
    return shown + (" (primary)" if m["primary"] else "")


def exe_name(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wintypes.DWORD(520)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(h)
    return ""


def is_cloaked(hwnd):
    v = wintypes.DWORD(0)
    dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(v), ctypes.sizeof(v))  # DWMWA_CLOAKED
    return bool(v.value)


def minimise_windows(device="all"):
    """Minimise normal app windows on the given display ('all' = every display). Returns their handles."""
    targets = None if device == "all" else {m["handle"] for m in list_monitors() if m["device"] == device}
    minimised = []
    my_pid = os.getpid()

    def cb(hwnd, lparam):
        try:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            if user32.GetWindow(hwnd, 4):                      # has an owner (dialogs etc.)
                return True
            if user32.GetWindowLongW(hwnd, -20) & 0x80:        # tool window
                return True
            if not user32.GetWindowTextLengthW(hwnd) or is_cloaked(hwnd):
                return True
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if cls.value in SKIP_CLASSES:
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == my_pid or exe_name(pid.value) in SKIP_EXES:
                return True
            if targets is not None and user32.MonitorFromWindow(hwnd, 2) not in targets:
                return True
            user32.ShowWindowAsync(hwnd, 7)                    # SW_SHOWMINNOACTIVE
            minimised.append(hwnd)
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return minimised


def restore_windows(handles):
    for hwnd in handles:
        if user32.IsWindow(hwnd) and user32.IsIconic(hwnd):
            user32.ShowWindowAsync(hwnd, 9)                    # SW_RESTORE


# ---------- game / video detection ----------
psapi = ctypes.WinDLL("psapi")
shell32 = ctypes.WinDLL("shell32")
psapi.EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]

GAME_PATH_HINTS = ("\\steamapps\\common\\", "\\epic games\\", "\\gog galaxy\\games\\", "\\xboxgames\\")
GAME_PATH_IGNORE = ("wallpaper_engine", "steamworks shared", "\\launcher\\", "\\redist")
BROWSERS = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe"}
VIDEO_PLAYERS = {"vlc.exe", "mpv.exe", "mpc-hc.exe", "mpc-hc64.exe", "potplayermini.exe",
                 "potplayermini64.exe", "wmplayer.exe"}
VIDEO_TITLES = ("youtube", "netflix", "twitch", "prime video", "disney+", "hulu", "hbo max", "crunchyroll",
                "vimeo", "plex", "apple tv", "paramount+", "peacock", "dailymotion", "bilibili")


def exe_path(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1040)
        size = wintypes.DWORD(1040)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        kernel32.CloseHandle(h)
    return ""


def game_running(extra=()):
    """Name of a running game (Steam/Epic/GOG/Xbox folders, or a program from your own list), or None."""
    pids = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
        return None
    for pid in pids[: needed.value // ctypes.sizeof(wintypes.DWORD)]:
        path = exe_path(pid).lower() if pid else ""
        if path and os.path.basename(path) in extra:
            return os.path.basename(path)
        if path and any(h in path for h in GAME_PATH_HINTS) and not any(i in path for i in GAME_PATH_IGNORE):
            return os.path.basename(path)
    return None


def fullscreen_app_active():
    """True if a fullscreen game/video (exclusive or borderless) is in the foreground."""
    state = ctypes.c_int(0)
    if shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0 and state.value in (2, 3, 4):
        return True  # busy / D3D fullscreen / presentation mode
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return False
    cls = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, cls, 256)
    if cls.value in SKIP_CLASSES or user32.GetWindowLongW(hwnd, -16) & 0xC00000:  # has a title bar
        return False
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    info = MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info)):
        return False
    m = info.rcMonitor
    return rect.left <= m.left and rect.top <= m.top and rect.right >= m.right and rect.bottom >= m.bottom


def foreground_media():
    """Describes video playback in the foreground window (browser tab title / video player), or None."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    name = exe_name(pid.value)
    if name in VIDEO_PLAYERS:
        return "video player"
    if name in BROWSERS:
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        if any(k in buf.value.lower() for k in VIDEO_TITLES):
            return "video in browser"
    return None


# ---------- is the PC playing something ----------
# The honest answer to 'is sound flowing right now' lives in Windows' Core Audio, behind COM calls that misbehave
# badly enough on some machines (an invalid pointer here, a fault there) that an app which must never crash would
# have to treat any of it as fatal. So this is the same kind of signal the games and calls already use: a list of
# known music and video players, matched against what is running. The trade-off is written where people can read
# it: a player left running but paused counts as busy, the same way a game sitting on its menu does - closing the
# player is the way to say you are really away.

MEDIA_PLAYERS = {"spotify", "itunes", "apple music", "musicbee", "foobar2000", "aimp", "vlc", "mpv", "mpc-hc",
                 "mpc-be", "wmplayer", "kodi", "jellyfish-media-player", "tidal", "amazon music", "deezer",
                 "dopamine", "xmplay64", "foobar", "music", "media player"}


def media_app_running():
    """Name of a music or video player that is running right now, or None."""
    pids = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
        return None
    for pid in pids[: needed.value // ctypes.sizeof(wintypes.DWORD)]:
        name = exe_name(pid) if pid else ""  # the array hands back plain ints, not c objects
        # exe_name keeps the .exe and the lower case; the list is written without the ending, so both forms match
        base = os.path.splitext(name)[0]
        if name in MEDIA_PLAYERS or base in MEDIA_PLAYERS:
            return base
    return None


# ---------- themes ----------
# 'bg' is the window, 'card' the panels settings sit in, 'stroke' their hairline border, 'accent' the one colour
# used for things you can act on. Every colour the interface uses comes from here, so a theme stays coherent and
# picking another one recolours the whole window at once. Two keys are not colours: 'name' is what the Appearance
# tab calls the theme, 'dark' says whether it is a dark window (Windows' title bar follows it, and a slider knob is
# filled white on a dark window, with the accent colour on a light one).
# The six Japanese ones are dark on purpose: this app exists to rest an OLED panel, and every one of them is the
# same 13 colours as the other two, so nothing in the interface can come out unreadable in one theme only.
THEMES = {
    "dark": {"bg": "#202020", "card": "#2b2b2b", "field": "#333333", "button": "#3a3a3a", "hover": "#464646",
             "stroke": "#3f3f3f", "trough": "#454545", "fg": "#f4f4f4", "muted": "#a6a6a6", "accent": "#4cc2ff",
             "accent_fg": "#00263a", "good": "#6ecf8b", "warn": "#f2b25c", "bad": "#f4878f",
             "name": "Sumi 墨 (ink)", "dark": True},
    "light": {"bg": "#f4f4f4", "card": "#ffffff", "field": "#fdfdfd", "button": "#eeeeee", "hover": "#e0e0e0",
              "stroke": "#dcdcdc", "trough": "#d0d0d0", "fg": "#1b1b1b", "muted": "#5f5f5f", "accent": "#0f6cbd",
              "accent_fg": "#ffffff", "good": "#0e7a41", "warn": "#8a5a00", "bad": "#c42b1c",
              "name": "Paper 和紙 (light)", "dark": False},
    # 桜: blossom pink on a plum-tinted dark
    "sakura": {"bg": "#241d21", "card": "#2f262b", "field": "#3a2f35", "button": "#46383f", "hover": "#54434c",
               "stroke": "#3f3339", "trough": "#4a3a42", "fg": "#f7edf0", "muted": "#b39fa6", "accent": "#f2a2b8",
               "accent_fg": "#3a1120", "good": "#86d3a2", "warn": "#f0b96a", "bad": "#f5878f",
               "name": "Sakura 桜 (blossom)", "dark": True},
    # 抹茶: the yellow-green of whisked tea, so it stays clear of the green used for 'this is fine'
    "matcha": {"bg": "#1c211c", "card": "#262d26", "field": "#2f372f", "button": "#3a443a", "hover": "#475347",
               "stroke": "#354035", "trough": "#3d483d", "fg": "#eef4ec", "muted": "#9fb0a0", "accent": "#b8d071",
               "accent_fg": "#232c08", "good": "#6ecf8b", "warn": "#efa04a", "bad": "#f4878f",
               "name": "Matcha 抹茶 (green tea)", "dark": True},
    # 藍: indigo, deeper and bluer than the plain dark theme's accent
    "ai": {"bg": "#1a2030", "card": "#232b40", "field": "#2c3550", "button": "#36405e", "hover": "#424e70",
           "stroke": "#303a52", "trough": "#394462", "fg": "#eaf0fb", "muted": "#9aa8c4", "accent": "#7aa2f7",
           "accent_fg": "#0d1330", "good": "#6ecf8b", "warn": "#f2b25c", "bad": "#f4878f",
           "name": "Ai 藍 (indigo)", "dark": True},
    # 金継ぎ: gold leaf on near-black, the repair-line colour, on warm grey cards
    "kintsugi": {"bg": "#1c1a17", "card": "#26231f", "field": "#2f2b26", "button": "#3a352f", "hover": "#47413a",
                 "stroke": "#36312b", "trough": "#3d3830", "fg": "#f2ece0", "muted": "#a99f8f", "accent": "#d9b356",
                 "accent_fg": "#241a00", "good": "#7fcf9a", "warn": "#e5874a", "bad": "#ef7b76",
                 "name": "Kintsugi 金継ぎ (gold)", "dark": True},
    # 紅葉: maple, so 'bad' is pink rather than red and 'warn' is gold rather than orange
    "momiji": {"bg": "#231a18", "card": "#2e2321", "field": "#392b28", "button": "#453431", "hover": "#533f3b",
               "stroke": "#3f302d", "trough": "#4a3834", "fg": "#f9ece8", "muted": "#bda39d", "accent": "#ef6a4a",
               "accent_fg": "#2b0b03", "good": "#7ecf9a", "warn": "#f2c14e", "bad": "#ff9aa8",
               "name": "Momiji 紅葉 (maple)", "dark": True},
    # 藤: wisteria purple
    "fuji": {"bg": "#201c28", "card": "#2a2534", "field": "#332d3f", "button": "#3e374d", "hover": "#4a425c",
             "stroke": "#393346", "trough": "#423b52", "fg": "#f2edf9", "muted": "#a89dbe", "accent": "#b39ae0",
             "accent_fg": "#1f1338", "good": "#74cf9b", "warn": "#f0b45c", "bad": "#f4878f",
             "name": "Fuji 藤 (wisteria)", "dark": True},
}
THEME_ORDER = ("dark", "light", "sakura", "matcha", "ai", "kintsugi", "momiji", "fuji")  # the order in the pick list


def lighten(hex_colour, amount):
    """Mix a #rrggbb colour toward white (amount > 0) or black (amount < 0) - for hover and pressed states."""
    number = int(hex_colour.lstrip("#"), 16)
    channels = [(number >> shift) & 0xFF for shift in (16, 8, 0)]
    target = 255 if amount >= 0 else 0
    return "#%02x%02x%02x" % tuple(round(channel + (target - channel) * abs(amount)) for channel in channels)


def ui_font(size, weight="normal", family=None):
    """A font from the UI family at a given size, for anything drawn outside the default Tk fonts."""
    return (family or UI_FAMILY, size, weight) if weight else (family or UI_FAMILY, size)


UI_FAMILY = "Segoe UI"        # replaced with 'Segoe UI Variable Text' at startup when Windows has it
user32.GetParent.argtypes = [wintypes.HWND]
user32.GetParent.restype = wintypes.HWND
dwmapi.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]


def set_titlebar_dark(window, dark):
    """Ask Windows to draw this window's title bar dark (Windows 10 20H1+ / 11). Harmless if unsupported."""
    try:
        window.update_idletasks()
        hwnd = user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if dark else 0)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))  # DWMWA_USE_IMMERSIVE_DARK_MODE
    except Exception:
        pass


# ---------- taskbar auto-hide ----------
class APPBARDATA(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND), ("uCallbackMessage", wintypes.UINT),
                ("uEdge", wintypes.UINT), ("rc", wintypes.RECT), ("lParam", wintypes.LPARAM)]


ABM_GETSTATE, ABM_SETSTATE = 4, 10
ABS_AUTOHIDE, ABS_ALWAYSONTOP = 1, 2
shell32.SHAppBarMessage.argtypes = [wintypes.DWORD, ctypes.POINTER(APPBARDATA)]
shell32.SHAppBarMessage.restype = ctypes.c_size_t
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND


def taskbar_hidden():
    """True if Windows' 'Automatically hide the taskbar' is on."""
    try:
        data = APPBARDATA()
        data.cbSize = ctypes.sizeof(data)
        return bool(shell32.SHAppBarMessage(ABM_GETSTATE, ctypes.byref(data)) & ABS_AUTOHIDE)
    except Exception:
        return False


def set_taskbar_hidden(hidden):
    data = APPBARDATA()
    data.cbSize = ctypes.sizeof(data)
    data.hWnd = user32.FindWindowW("Shell_TrayWnd", None)
    data.lParam = ABS_AUTOHIDE if hidden else ABS_ALWAYSONTOP
    shell32.SHAppBarMessage(ABM_SETSTATE, ctypes.byref(data))


# ---------- desktop icons / display power / tray ----------
UI_STATE_FILE = APP_DIR / "ui_state.json"
user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowExW.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def desktop_icons_window():
    """The desktop's icon list. Wallpaper Engine moves it under a WorkerW window, so look under both."""
    found = []

    def cb(hwnd, lparam):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value in ("Progman", "WorkerW"):
            view = user32.FindWindowExW(hwnd, None, "SHELLDLL_DefView", None)
            if view:
                icons = user32.FindWindowExW(view, None, "SysListView32", None)
                if icons:
                    found.append(icons)
                    return False  # stop searching
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return found[0] if found else None


def desktop_icons_visible():
    icons = desktop_icons_window()
    return bool(icons and user32.IsWindowVisible(icons))


def set_desktop_icons(visible):
    icons = desktop_icons_window()
    if icons:
        user32.ShowWindow(icons, 5 if visible else 0)  # SW_SHOW / SW_HIDE


def display_off():
    user32.PostMessageW(0xFFFF, 0x0112, 0xF170, 2)  # broadcast WM_SYSCOMMAND / SC_MONITORPOWER / off


def tray_rgba(hex_colour):
    """'#rrggbb' from a theme table, as the (red, green, blue, alpha) tuple Pillow draws with."""
    number = int(hex_colour.lstrip("#"), 16)
    return (number >> 16 & 0xFF, number >> 8 & 0xFF, number & 0xFF, 255)


def mix_rgba(one, two, amount):
    """Blend two RGBA tuples: 0 is all 'one', 1 is all 'two'. Used to quieten the tray icon rather than draw a
    different shape for it, so the moon stays the moon."""
    return tuple(round(a + (b - a) * amount) for a, b in zip(one, two))


def make_tray_image(tint=(240, 240, 240, 255), dark=True, state="watch"):
    """The tray icon: a crescent moon in a ring, in the theme's colour, shaped by what the app is doing.

      'watch'   the moon filled in - waiting for you to stop touching the mouse
      'black'   the disc filled and the moon cut out of it - the screen is black right now
      'paused'  the same moon, quietened toward the disc - nothing will happen while this shows
      'problem' drawn in the theme's 'bad' colour - something needs you

    'tint' is normally the theme's accent, or its 'bad' colour for a problem. 'dark' is the theme's own answer,
    because a dark disc disappears against a pale taskbar."""
    disc = (20, 20, 20, 255) if dark else (250, 250, 250, 255)
    if state == "paused":
        tint = mix_rgba(tint, disc, 0.66)
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if state == "black":  # turned inside out, so it is unmistakable without reading a word
        d.ellipse((4, 4, 60, 60), fill=tint, outline=tint, width=4)
        d.ellipse((22, 16, 54, 48), fill=disc)
        d.ellipse((30, 11, 62, 43), fill=tint)
    else:
        d.ellipse((4, 4, 60, 60), fill=disc, outline=tint, width=4)
        d.ellipse((22, 16, 54, 48), fill=tint)
        d.ellipse((30, 11, 62, 43), fill=disc)
    return img


# ---------- transparent taskbar ----------
# Windows has no official setting for a fully clear taskbar. This uses the same undocumented call as
# TranslucentTB (SetWindowCompositionAttribute); Windows re-asserts its own look now and then, so it is re-applied.
# Since 26H2 (26300.10066, KB5132057) the call is still honoured but Windows repaints the bar in its own look more
# often, so the result is checked on screen (translucency_gap below) instead of trusting the call's return value.
class ACCENTPOLICY(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]


class WINCOMPATTRDATA(ctypes.Structure):
    _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p), ("SizeOfData", ctypes.c_size_t)]


def taskbar_windows():
    """The main taskbar plus the taskbar on any other monitors."""
    found = []
    main = user32.FindWindowW("Shell_TrayWnd", None)
    if main:
        found.append(main)
    child = None
    while True:
        child = user32.FindWindowExW(None, child, "Shell_SecondaryTrayWnd", None)
        if not child:
            break
        found.append(child)
    return found


def set_taskbar_clear(enabled, opacity_percent=0):
    """enabled: make the taskbar background transparent (0% = crystal clear, higher = darker black tint).
    disabled: hand the taskbar back to Windows' normal look."""
    set_attr = user32.SetWindowCompositionAttribute
    set_attr.argtypes = [wintypes.HWND, ctypes.POINTER(WINCOMPATTRDATA)]
    set_attr.restype = wintypes.BOOL
    for hwnd in taskbar_windows():
        accent = ACCENTPOLICY()
        if enabled:
            accent.AccentState = 2  # ACCENT_ENABLE_TRANSPARENTGRADIENT
            accent.AccentFlags = 2
            alpha = max(1, int(opacity_percent * 255 / 100))  # never exactly 0, which some builds treat specially
            accent.GradientColor = alpha << 24  # black tint at this opacity
        else:
            accent.AccentState = 0  # ACCENT_DISABLED
        data = WINCOMPATTRDATA(19, ctypes.cast(ctypes.byref(accent), ctypes.c_void_p), ctypes.sizeof(accent))
        set_attr(hwnd, ctypes.byref(data))  # 19 = WCA_ACCENT_POLICY


def bar_rectangle(hwnd=None):
    """Where a taskbar window sits on the desktop, as (left, top, right, bottom)."""
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd or user32.FindWindowW("Shell_TrayWnd", None), ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def bar_is_shown(hwnd=None):
    """False when 'automatically hide the taskbar' has the bar out of sight: Windows then parks its window just
    below the desktop, so its colours cannot be read and there is nothing to see through either."""
    left, top, right, bottom = bar_rectangle(hwnd)
    vleft, vtop = user32.GetSystemMetrics(76), user32.GetSystemMetrics(77)  # SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN
    vright, vbottom = vleft + user32.GetSystemMetrics(78), vtop + user32.GetSystemMetrics(79)
    return min(bottom, vbottom) - max(top, vtop) >= 10


def screen_pixel(hdc, x, y):
    """The colour actually on screen at x,y as (r, g, b), or None."""
    colour = gdi32.GetPixel(hdc, x, y)
    return None if colour == 0xFFFFFFFF else (colour & 255, (colour >> 8) & 255, (colour >> 16) & 255)


def translucency_gap(hwnd=None):
    """How see-through a taskbar looks at this instant, as 0-255: the average distance between the bar's colour
    and the wallpaper just next to it, both read from the screen one after the other. A solid bar scores ~45 on
    the same desktop, a clear one ~25; a wallpaper that is dark as the bar scores low either way. -1 when nothing
    can be read (bar hidden, screen locked). Windows accepts these accent calls and then often paints its own
    look back over them, so measuring what you see is the only way to know whether it held."""
    hwnd = hwnd or user32.FindWindowW("Shell_TrayWnd", None)
    if not hwnd or not bar_is_shown(hwnd):
        return -1
    left, top, right, bottom = bar_rectangle(hwnd)
    side = top - 12 if top > 24 else bottom + 12  # a strip of bare wallpaper above (or below) the bar
    middle = top + (bottom - top) // 2
    hdc, total, seen = user32.GetDC(None), 0.0, 0
    try:
        for frac in (0.05, 0.12, 0.22, 0.62, 0.74, 0.88):  # near the edges, where the bar holds no icons
            x = int(left + (right - left) * frac)
            bar, wall = screen_pixel(hdc, x, middle), screen_pixel(hdc, x, side)
            if bar and wall:
                total += sum(abs(a - b) for a, b in zip(bar, wall)) / 3
                seen += 1
    finally:
        user32.ReleaseDC(None, hdc)
    return round(total / seen, 1) if seen else -1


def mean(values):
    return round(sum(values) / len(values), 1) if values else -1


def median(values):
    """Middle reading, not the average: one frame caught mid-repaint should not decide what the taskbar looks like."""
    if not values:
        return -1
    ordered = sorted(values)
    middle = len(ordered) // 2
    return round(ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2, 1)


# Experimental fallback: fade the WHOLE taskbar (icons and clock too) with ordinary window transparency.
user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]
_LAYERED_BY_US = set()


user32.GetLayeredWindowAttributes.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
                                              ctypes.POINTER(ctypes.c_ubyte), ctypes.POINTER(wintypes.DWORD)]
user32.GetLayeredWindowAttributes.restype = wintypes.BOOL


def layered_alpha(hwnd):
    """The window's current transparency (0-255), or None if it isn't a layered window."""
    key, alpha, flags = wintypes.DWORD(), ctypes.c_ubyte(), wintypes.DWORD()
    if user32.GetLayeredWindowAttributes(hwnd, ctypes.byref(key), ctypes.byref(alpha), ctypes.byref(flags)):
        return alpha.value if flags.value & 2 else None
    return None


def set_taskbar_fade(enabled, visible_percent=30):
    for hwnd in taskbar_windows():
        style = user32.GetWindowLongPtrW(hwnd, -20)  # GWL_EXSTYLE
        if enabled:
            if not style & 0x80000:  # WS_EX_LAYERED
                user32.SetWindowLongPtrW(hwnd, -20, style | 0x80000)
                _LAYERED_BY_US.add(hwnd)
            alpha = max(8, min(255, int(visible_percent * 255 / 100)))
            if layered_alpha(hwnd) != alpha:  # already right? then leave the taskbar alone (re-applying can blink)
                user32.SetLayeredWindowAttributes(hwnd, 0, alpha, 2)  # LWA_ALPHA
        else:
            if layered_alpha(hwnd) not in (None, 255):
                user32.SetLayeredWindowAttributes(hwnd, 0, 255, 2)
            if hwnd in _LAYERED_BY_US:
                user32.SetWindowLongPtrW(hwnd, -20, style & ~0x80000)
                _LAYERED_BY_US.discard(hwnd)


# ---------- taskbar diagnostics ----------
gdi32 = ctypes.WinDLL("gdi32")
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.EnumChildWindows.argtypes = [wintypes.HWND, WNDENUMPROC, wintypes.LPARAM]
gdi32.GetPixel.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.GetPixel.restype = wintypes.DWORD


def class_name(hwnd):
    buf = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buf, 128)
    return buf.value


def windows_build():
    """e.g. '26300.10075' (build number + update revision)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as k:
            build = winreg.QueryValueEx(k, "CurrentBuildNumber")[0]
            try:
                return f"{build}.{winreg.QueryValueEx(k, 'UBR')[0]}"
            except OSError:
                return str(build)
    except Exception:
        return "unknown"


def describe_taskbar():
    """Class names of the taskbar windows and their children - shows how Windows has built the taskbar."""
    lines = []
    for hwnd in taskbar_windows():
        lines.append(f"  {class_name(hwnd)}")
        kids = []

        def cb(child, lparam):
            kids.append(class_name(child))
            return True

        user32.EnumChildWindows(hwnd, WNDENUMPROC(cb), 0)
        lines += [f"      child: {k}" for k in kids[:15]]
    return lines or ["  (taskbar window not found)"]


# ---------- TranslucentTB hand-off (Windows 11's XAML taskbar) ----------
# Since Windows 11 the taskbar is drawn with XAML inside Explorer, and the accent call above is ignored by it -
# Windows paints its own look back over anything tried from outside the process. TranslucentTB reached the same
# wall and went through it: it loads a helper into explorer.exe and restyles the bar's XAML brushes from inside.
# Its 2026.4 release (November 2026) is what makes the see-through look work again on build 26300.10075, which
# moved the bar's XAML element into new containers and broke the older detection.
# This app never puts code inside Explorer - that is TranslucentTB's job, and its maintenance treadmill. What it
# does instead is hand over: launch TranslucentTB, write 'clear' into its live settings file (the running app
# reloads about 200 ms after a save, no restart needed), and measure the result with the same on-screen readings
# used everywhere else. The portable zip has no fixed home to find and is left alone.
TTB_STORE_ID = "9PF4KZ2VN4W9"  # the Microsoft Store listing; winget's msstore id is the same number
TTB_EXE = "translucenttb.exe"
TTB_ACCENTS = ("normal", "opaque", "clear", "blur", "acrylic")  # lowercase is the only spelling it reads


def taskbar_is_xaml(build=None):
    """True on Windows 11 and newer (build 22000+), where the taskbar is drawn with XAML inside Explorer: the
    accent call cannot make that bar fully see-through, so TranslucentTB is the dependable route there. Pass a
    build string to ask about a version instead of the one running."""
    build = build if build is not None else windows_build()
    try:
        return int(str(build).split(".")[0]) >= 22000
    except ValueError:
        return False


def find_translucenttb(packages_dir=None):
    """What this PC has of TranslucentTB: installed (Store/winget/App-Installer package), running, where its
    settings file lives and how to start it. Pass packages_dir to look somewhere else - the self-test does."""
    info = {"installed": False, "running": False, "package_dir": None, "settings_path": None, "aumid": None}
    info["running"] = TTB_EXE in running_exe_names()
    base = Path(packages_dir) if packages_dir else Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    try:
        hits = sorted((p for p in base.glob("*TranslucentTB*") if p.is_dir()), key=lambda p: len(p.name))
    except OSError:
        hits = []
    if hits:
        pkg = hits[0]  # the shortest name is the real package family folder, not some stray directory
        info.update(installed=True, package_dir=str(pkg), settings_path=str(pkg / "RoamingState" / "settings.json"),
                    aumid=f"{pkg.name}!TranslucentTB")  # the package's Start-menu entry id
    return info


def launch_translucenttb(info=None):
    """Start TranslucentTB: through its AppsFolder entry when the package is there, else through the ttb alias
    the package registers. Explorer does the launching, so nothing here can hang or bring this app down."""
    info = info or find_translucenttb()
    quiet = subprocess.DEVNULL
    if info["aumid"]:
        try:
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{info['aumid']}"], stdout=quiet, stderr=quiet)
            return True
        except OSError:
            pass
    try:
        alias = Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "WindowsApps" / "ttb.exe"
        if alias.exists():
            subprocess.Popen([str(alias)], stdout=quiet, stderr=quiet)
            return True
    except OSError:
        pass
    return False


def read_json_leniently(text):
    """Parse JSON the way TranslucentTB reads its own settings file: // and /* */ comments and trailing commas
    are allowed (RapidJSON with those flags), a leading byte-order mark is ignored. Returns (value, None) when it
    parses, (None, reason) when it does not - and a file this app could not parse is never one to write over."""
    if text.startswith("\ufeff"):
        text = text[1:]
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == '"':
                    break
                j += 1
            if j >= n:
                return None, "a string never ends"
            out.append(text[i:j + 1])  # a // inside a string is part of the string, not a comment
            i = j + 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            if j < 0:
                return None, "a /* comment never ends"
            i = j + 2
            continue
        if c == ",":  # drop it when the next real token closes a list or object: TranslucentTB allows that
            j = i + 1
            while j < n:
                if text[j] in " \t\r\n":
                    j += 1
                elif text.startswith("//", j):
                    k = text.find("\n", j)
                    j = n if k < 0 else k + 1
                elif text.startswith("/*", j):
                    k = text.find("*/", j + 2)
                    j = n if k < 0 else k + 2
                else:
                    break
            if j < n and text[j] in "]}":
                i += 1
                continue
        out.append(c)
        i += 1
    try:
        return json.loads("".join(out)), None
    except ValueError as e:
        return None, str(e)


def _ttb_settings(packages_dir=None):
    """TranslucentTB's settings file as (path, data, error): path is None when it is not installed, data is
    None when there is no file yet (an empty dict) or it cannot be parsed, and error explains why."""
    info = find_translucenttb(packages_dir)
    if not info["installed"]:
        return None, None, "not installed"
    path = Path(info["settings_path"])
    if not path.exists():
        return path, {}, None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        return path, None, f"couldn't be read: {e}"
    data, err = read_json_leniently(text)
    if err or not isinstance(data, dict):
        return path, None, "it could not be parsed"
    return path, data, None


def set_ttb_desktop_clear(accent="clear", packages_dir=None):
    """Ask TranslucentTB for a desktop look on the taskbar, keeping every other setting its file already holds.
    'clear' is the fully see-through one; the check uses 'opaque' as the solid end of the measurement. The
    running app reloads the file about 200 ms after it is saved, so no restart is needed. A file that cannot be
    parsed is never written over - that file is not this app's to replace. Returns (True, message) or
    (False, reason)."""
    path, data, err = _ttb_settings(packages_dir)
    if path is None:
        return False, "TranslucentTB is not installed on this PC."
    if err:
        return False, (f"TranslucentTB's settings file {err}. Open it from TranslucentTB's tray icon "
                       "(Advanced > Edit settings), fix it or delete the file, then try again.")
    desktop = data.get("desktop_appearance")
    if desktop is None:
        desktop = {}
    elif not isinstance(desktop, dict):
        return False, ("TranslucentTB's settings file holds something unexpected where 'desktop_appearance' "
                       "should be. Fix it from TranslucentTB's tray icon (Advanced > Edit settings), then try "
                       "again.")
    desktop = dict(desktop)
    desktop.update({"accent": accent, "color": "#00000000", "show_line": False})
    data["desktop_appearance"] = desktop
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except OSError as e:
        return False, f"Couldn't write TranslucentTB's settings file: {e}"
    return True, (f"TranslucentTB's settings now ask for '{accent}'. It reloads its settings about a second "
                  "after the save - give the bar a moment.")


def ttb_desktop_accent(packages_dir=None):
    """The accent TranslucentTB's settings file asks for on the desktop, or None when there is no file, it
    cannot be read, or it asks for something else. Used by the check to say what the bar is meant to look like,
    and by the hand-off to know what to put back afterwards."""
    _path, data, err = _ttb_settings(packages_dir)
    if err or not isinstance(data, dict):
        return None
    desktop = data.get("desktop_appearance")
    accent = desktop.get("accent") if isinstance(desktop, dict) else None
    return accent if isinstance(accent, str) else None


TTB_WINGET_ID = "CharlesMilette.TranslucentTB"  # the package's own id in winget's community repository


def winget_available():
    """True when winget can be run: it ships with Windows 11 (App Installer); Windows 10 PCs often do not have
    it until it is fetched from the Microsoft Store."""
    return shutil.which("winget") is not None


def ttb_winget_command():
    """The winget command that installs TranslucentTB from its own project's package: the two agreement flags
    are what keeps it from stopping to ask anything mid-way. The package installs for the current user only, so
    no administrator prompt appears."""
    return ["winget", "install", "-e", "--id", TTB_WINGET_ID,
            "--accept-package-agreements", "--accept-source-agreements"]


def install_translucenttb(timeout=300):
    """Install TranslucentTB with winget, without leaving this window. Returns (True, message) when the package
    is there afterwards, (False, reason) with the reason winget gave when it is not. Running it twice is safe:
    winget finds the package already there and changes nothing."""
    if not winget_available():
        return False, ("winget is not available on this PC - it comes with App Installer from the "
                       "Microsoft Store.")
    try:
        done = subprocess.run(ttb_winget_command(), capture_output=True, text=True, timeout=timeout,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False, (f"winget was still working after {timeout // 60} minutes - check the internet connection "
                       "and press the button again.")
    except OSError as e:
        return False, f"winget could not be started: {e}"
    # winget exits oddly for 'already installed', so the package on the PC is the truth, not the exit code
    if done.returncode == 0 or find_translucenttb()["installed"]:
        return True, "TranslucentTB is installed."
    tail = [line for line in (done.stdout or "").splitlines() if line.strip()]
    why = tail[-1].strip() if tail else f"winget exited with {done.returncode}"
    return False, f"winget did not install TranslucentTB: {why}"


# ---------- screen time recorder ----------
STATS_FILE = APP_DIR / "screen_time.json"


def load_stats():
    try:
        data = json.loads(STATS_FILE.read_text(encoding="utf-8"))
        if isinstance(data.get("days"), dict):
            if not isinstance(data.get("rest"), dict):  # older files have no rest hours; start them empty
                data["rest"] = {}
            if not isinstance(data.get("reminded"), dict):  # nor the memory of past tray reminders
                data["reminded"] = {}
            return data
    except (OSError, ValueError, AttributeError):
        pass
    return {"days": {}, "rest": {}, "reminded": {}}


def format_duration(seconds):
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


# ---------- schedule, calls, updates, screens, install ----------
def parse_hhmm(text):
    """'22:30' -> minutes after midnight, or None if it isn't a valid time."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text))
    if not m:
        return None
    hours, minutes = int(m.group(1)), int(m.group(2))
    return hours * 60 + minutes if hours < 24 and minutes < 60 else None


def in_time_window(now_minutes, start, end):
    """True if the time is inside start..end. Windows that cross midnight (22:00-07:00) work too."""
    if start is None or end is None or start == end:
        return False
    if start < end:
        return start <= now_minutes < end
    return now_minutes >= start or now_minutes < end


def capture_in_use():
    """Name of an app that is using the microphone or camera right now (a call), or None."""
    try:
        import winreg
    except ImportError:
        return None
    base = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"
    for device in ("microphone", "webcam"):
        for sub in ("", "\\NonPackaged"):
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{base}\\{device}{sub}")
            except OSError:
                continue
            with key:
                index = 0
                while True:
                    try:
                        name = winreg.EnumKey(key, index)
                    except OSError:
                        break
                    index += 1
                    if name == "NonPackaged":
                        continue
                    try:
                        with winreg.OpenKey(key, name) as app:
                            started = winreg.QueryValueEx(app, "LastUsedTimeStart")[0]
                            stopped = winreg.QueryValueEx(app, "LastUsedTimeStop")[0]
                    except OSError:
                        continue
                    if started and started > stopped:  # a stop time of 0 means it is still in use
                        return name.replace("#", "\\").split("\\")[-1]
    return None


def parse_version(text):
    numbers = re.findall(r"\d+", str(text))
    return tuple(int(n) for n in numbers[:4]) or None


RELEASES_URL = "https://api.github.com/repos/1delayyy/OLED-Screensaver/releases/latest"
DAILY = 86400  # how long to leave between asking GitHub again


def github_latest(url=RELEASES_URL, timeout=8):
    """Ask GitHub which release is the newest, and what it says about it: {'version', 'notes', 'date', 'page',
    'file': {'name', 'url', 'size', 'sha256'} or None}.

    GitHub has no way of telling an app anything, so the app asks - once when it starts and then about once a day.
    The release's own notes come back in the same reply, which is what lets the app show you what is new rather
    than just a number: the notes on the GitHub release are written out of CHANGELOG.md when a version is
    published, so the two of them say the same thing."""
    import urllib.request
    request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME} {APP_VERSION}",
                                                   "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        data = json.loads(response.read(600000).decode("utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise ValueError("that address gave something which is not a release")
    return {"version": str(data.get("tag_name") or data.get("name") or "").strip().lstrip("vV"),
            "notes": str(data.get("body") or ""),
            "date": str(data.get("published_at") or "")[:10],
            "page": str(data.get("html_url") or ""),
            "file": pick_windows_zip(data.get("assets") or [])}


def pick_windows_zip(assets):
    """The zip of the program for Windows out of a release's files - deliberately not the source zip, which has no
    .exe in it to run. Returns {'name', 'url', 'size', 'sha256'}; sha256 is empty when GitHub publishes no digest.
    """
    for must_say_windows in (True, False):  # prefer a file that says which system it is for, then take any program zip
        for asset in assets:
            name = str(asset.get("name") or "").lower()
            if not name.endswith(".zip") or "source" in name:
                continue
            if must_say_windows and "windows" not in name:
                continue
            digest = str(asset.get("digest") or "")  # GitHub writes this as "sha256:<hex>"
            return {"name": str(asset.get("name") or ""),
                    "url": str(asset.get("browser_download_url") or ""),
                    "size": int(asset.get("size") or 0),
                    "sha256": digest.split(":", 1)[1].lower() if digest.lower().startswith("sha256:") else ""}
    return None


def sha256_of(path, block=1 << 20):
    """The SHA-256 of a file, in lower-case hex."""
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(block), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def download_file(url, dest, progress=None, timeout=30, block=1 << 16):
    """Fetch 'url' into 'dest', saying now and then how far it has got. Writes to a name of its own so a half
    download is never mistaken for a finished one, and refuses to pretend success: a short file is an error."""
    import urllib.request
    request = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME} {APP_VERSION}"})
    dest = Path(dest)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        said = -1
        with dest.open("wb") as handle:
            while True:
                chunk = response.read(block)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
                if progress and total:
                    percent = int(done * 100 / total)
                    if percent // 10 != said:
                        said = percent // 10
                        progress(f"Downloading... {percent}%")
    if total and done < total:
        raise ValueError(f"the download stopped after {done} of {total} bytes")
    return done


def release_notes(body):
    """A GitHub release's notes, without the markdown punctuation: headings lose their hashes, bullets become dots,
    blank lines are kept to one. The words are the changelog's own, so this only makes them plain to read."""
    out = []
    for line in str(body or "").replace("\r", "").split("\n"):
        text = line.strip()
        if text.startswith(("<!--", "![", "[![")):  # comments and pictures, which this box cannot show
            continue
        while text.startswith("#"):
            text = text.lstrip("#").strip()
        if text[:2] in ("* ", "- ") or text[:3] == "-  ":
            text = "\u2022 " + text[2:].strip()
        out.append(text)
    text = "\n".join(out)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def unpack_zip(zip_path, into):
    """Unpack a release zip into 'into' and return the folder that holds the program. The zips are built with one
    folder at the top ('OLED Screensaver/...'), so that folder is the answer; if that ever changes, the folder it
    was unpacked into is."""
    into.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as archive:
        names = [name for name in archive.namelist() if name.strip()]
        archive.extractall(into)
    tops = {name.split("/")[0] for name in names if "/" in name}
    if len(tops) == 1:
        only = into / tops.pop()
        if only.is_dir():
            return only
    return into


def update_target():
    """(folder, why-not): the program folder an update would replace, or None with the reason there isn't one.
    Running from source means there is no program folder to replace, and a folder Windows will not let this app
    write means the same thing - it can tell you about an update, but it cannot install it."""
    if not FROZEN:
        return None, "This copy is running from source, so there is no program folder here to replace."
    folder = Path(sys.executable).resolve().parent
    if not folder.is_dir():
        return None, f"The program folder cannot be found ({folder})."
    probe = folder / ".write_test"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink()
    except OSError:
        return None, f"There is no permission to write in {folder}. Reinstall where you own the folder."
    return folder, ""


def handover_script(bat, folder, incoming, aside, exe, pid, log_path):
    """The small .bat that finishes an update once this app has closed, as text. The app writes it, runs it
    detached, and closes - and from that moment this is all that happens, so it is kept dull and readable:
    wait for this process to be gone, move the old folder aside, move the new one into its place, start the
    program again, then delete the old folder and itself. Nothing else.

    If the new files will not move in, the old ones are put back and started again: a failed update must leave you
    with the program you had, not with a folder that does not exist. Every step is written to 'log_path', because
    by then the app is gone and cannot explain a failure to anybody - a swap that went wrong is otherwise invisible.
    """
    return f'''@echo off
rem {APP_NAME} update - run by Windows after the app has closed. Safe to delete by hand.
setlocal enableextensions
set "PID={pid}"
set "FOLDER={folder}"
set "NEW={incoming}"
set "OLD={aside}"
set "EXE={exe}"
set "LOG={log_path}"

echo waiting for the app to close >> "%LOG%"
:waitexit
tasklist /fi "PID eq %PID%" /nh >nul 2>&1 | find "%PID%" >nul
if not errorlevel 1 (
  ping -n 2 127.0.0.1 >nul
  goto waitexit
)

if exist "%OLD%" rd /s /q "%OLD%"
echo moving the old files aside >> "%LOG%"
if exist "%FOLDER%" move /y "%FOLDER%" "%OLD%" >> "%LOG%" 2>&1
if exist "%FOLDER%" echo failed: the old folder would not move, so nothing else was touched >> "%LOG%" & exit /b 1
echo putting the new files in place >> "%LOG%"
move /y "%NEW%" "%FOLDER%" >> "%LOG%" 2>&1
if exist "%FOLDER%" goto restored
echo failed: the new files would not move - putting the old ones back >> "%LOG%"
move /y "%OLD%" "%FOLDER%" >> "%LOG%" 2>&1
start "" "%FOLDER%\\%EXE%"
echo the old version was started again >> "%LOG%"
exit /b 1

:restored
echo starting the app again >> "%LOG%"
start "" "%FOLDER%\\%EXE%"
rd /s /q "%OLD%"
echo done >> "%LOG%"
rem this is the last line: cmd reads a script as it runs it, so the run is over the moment this deletes itself and
rem the exit code is whatever cmd makes of that - which is why every step above is written to the log instead
cd /
del /q "%~f0"
'''


def running_exe_names():
    """Lower-case program names of everything running right now."""
    pids = (wintypes.DWORD * 4096)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
        return set()
    names = set()
    for pid in pids[: needed.value // ctypes.sizeof(wintypes.DWORD)]:
        path = exe_path(pid) if pid else ""
        if path:
            names.add(os.path.basename(path).lower())
    return names


def screen_selectors(we_dir):
    """The screens Wallpaper Engine knows about: [{'selector', 'file', 'title', 'key'}, ...], one entry per screen.
    The selector is the monitor number (Wallpaper Engine counts from 0) or its own location id; None means 'the
    main screen'. Screens Wallpaper Engine still remembers from a monitor that is not plugged in are left out."""
    connected = len(list_monitors()) or 99
    screens, seen = [], set()
    for e in read_entries(we_dir):
        m = re.search(r"(?i)monitor\s*(\d+)$", e["key"])
        if m and int(m.group(1)) >= connected:
            continue  # Wallpaper Engine keeps screens that are no longer connected
        if e["key"] not in seen:
            seen.add(e["key"])
            selector = int(m.group(1)) if m else (e["key"] or None)
            screens.append({"selector": selector, "file": e["file"], "title": e["title"], "key": e["key"]})
    return screens


def resource_path(name):
    """A file bundled with the program (works both as a script and as the packaged .exe)."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent)) / name


def icon_cache_dir():
    """Where the per-theme icons are kept: beside the settings when packaged, in the temp folder when run from
    source, so a development run never leaves files in the repository."""
    return APP_DIR if FROZEN else Path(tempfile.gettempdir()) / "oled-screensaver-icons"


def theme_icon_path(key, theme):
    """The .ico of one theme, drawn from the shared art with that theme's palette and cached on disk: built once
    per theme per version, reused from then on. Older versions' files are cleaned out as they are passed by."""
    folder = icon_cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("icon-*.ico"):
        if not old.name.startswith(f"icon-{APP_VERSION}-"):
            old.unlink(missing_ok=True)
    path = folder / f"icon-{APP_VERSION}-{key}.ico"
    if not path.exists():
        path.write_bytes(icon_art.ico_bytes(icon_art.SIZES, icon_art.palette_for(theme)))
    return path


def set_window_icon(root, key=None, theme=None):
    """The window's icon: the theme's own one when a theme is named, the shipped oled.ico otherwise (the
    installer dialog and anything before the first theme is known). A missing icon should never stop the app."""
    try:
        path = theme_icon_path(key, theme) if key and theme else resource_path("oled.ico")
        if Path(path).exists():
            root.iconbitmap(default=str(path))
    except Exception:
        pass


INSTALL_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / APP_NAME
# Not a .lnk: this is a second name for the installed .exe (see start_menu_entry), and Windows decides what a file
# in the Start menu is by its ending, so a link to a program has to be called .exe to be run as one.
START_MENU_LINK = (Path(os.environ.get("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Start Menu"
                   / "Programs" / f"{APP_NAME}.exe")
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\OLEDScreensaverByDelay"


def start_menu_entry(link, target):
    """Give the installed program a Start Menu entry by linking to the .exe: a second NTFS name for the same file.

    A real .lnk would carry launch arguments of its own, but making one means Windows' shortcut object, and calling
    that object's 'set the target path' method from Python faults inside Windows' own control-flow guard on this
    build (every other call to it works - only that one goes into a guard stub and dies). The other usual way, a
    throw-away VBScript for wscript.exe to run, is what malware does and what antivirus software holds: it hung
    this app for half a minute. A link needs no process, no helper and no extra package, and Windows shows the
    .exe with its own icon. It cannot carry arguments, so clicking it opens the window - which is the point when
    you click it yourself, and the 'start with Windows' entry uses --minimized through the registry instead."""
    link.parent.mkdir(parents=True, exist_ok=True)
    for stale in (link, link.with_suffix(".lnk")):  # an older install left a .lnk pointing at the .exe that day
        try:
            stale.unlink(missing_ok=True)
        except OSError:
            pass  # an old entry we cannot remove is still reported on by the health check
    try:
        os.link(str(target), str(link))
        return True
    except OSError as e:
        log(f"a Start Menu entry could not be made ({e}) - the program is installed all the same")
        return False


def close_running_copy(wait_seconds=10):
    """Ask a running copy to close (through a flag file) and wait for it. True when nothing is running."""
    if not instance_running():
        return True
    try:
        QUIT_FLAG.write_text("quit", encoding="utf-8")
    except OSError:
        return False
    deadline = time.time() + wait_seconds
    try:
        while time.time() < deadline:
            if not instance_running():
                return True
            time.sleep(0.3)
        return False
    finally:
        remove_flag(QUIT_FLAG)  # never leave a flag behind that could close a later launch


def install_app():
    """Copy this program into your programs folder, add a Start Menu shortcut and an 'Installed apps' entry.
    Returns (ok, message)."""
    if not FROZEN:
        return False, "Installing only works from the packaged .exe (build it with build_exe.bat)."
    import winreg
    target = INSTALL_DIR / f"{APP_NAME}.exe"
    if not close_running_copy():  # a running copy would block replacing the files, and would hold the one-copy lock
        return False, "Please close OLED Screensaver (Quit button) and run the installer again."
    here = Path(sys.executable).resolve().parent
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    if here != INSTALL_DIR.resolve():
        if (here / "_internal").is_dir():
            # A folder build: the .exe plus the files it reads next to itself. This is what the install should copy,
            # and it is also the point of building it that way - the path in the autostart entry stays the same
            # through every update, so antivirus software can allow one program instead of a new temp folder each
            # time, and nothing unpacks itself to %TEMP% on every start, which is the behaviour that gets flagged.
            shutil.copytree(here, INSTALL_DIR, dirs_exist_ok=True)
        else:
            shutil.copy2(sys.executable, target)  # an older single-file build: one file is the whole program
    start_menu_entry(START_MENU_LINK, target)
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
        for name, value in (("DisplayName", APP_NAME), ("DisplayVersion", APP_VERSION), ("Publisher", APP_AUTHOR),
                            ("InstallLocation", str(INSTALL_DIR)), ("DisplayIcon", str(target)),
                            ("UninstallString", f'"{target}" --uninstall')):
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
        winreg.SetValueEx(key, "NoModify", 0, winreg.REG_DWORD, 1)
        winreg.SetValueEx(key, "NoRepair", 0, winreg.REG_DWORD, 1)
    if startup_is_on():  # you already start with Windows: move that entry from this copy to the installed one
        set_startup(True, startup_command(target))
    return True, str(target)


def undo_ui_changes():
    """Put back anything this app changed on your desktop (icons, taskbar look, Windows' own screensaver)."""
    for undo in (lambda: set_taskbar_clear(False), lambda: set_taskbar_fade(False)):
        try:
            undo()
        except Exception:
            pass
    saved = load_settings().get("screensaver_saved")  # only put it back if this app was the one that switched it off
    if isinstance(saved, dict) and "active" in saved:
        try:
            set_windows_screensaver(str(saved["active"]))
        except Exception:
            pass
    try:
        if UI_STATE_FILE.exists():
            state = json.loads(UI_STATE_FILE.read_text(encoding="utf-8"))
            if state.get("icons"):
                set_desktop_icons(True)
            if state.get("taskbar"):
                set_taskbar_hidden(False)
            UI_STATE_FILE.unlink(missing_ok=True)
    except (OSError, ValueError):
        pass


def uninstall_app(delete_settings=False):
    """Remove the shortcut, startup entry and 'Installed apps' entry, then delete the program folder."""
    close_running_copy()
    undo_ui_changes()
    try:
        set_startup(False)  # removes the Run key value, and an old Startup script if one is left over
    except OSError:
        pass
    for path in (START_MENU_LINK, STARTUP_VBS):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        import winreg
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except (OSError, ImportError):
        pass
    if delete_settings:
        shutil.rmtree(APP_DIR, ignore_errors=True)
    if FROZEN and INSTALL_DIR.exists():
        # a running .exe can't delete itself, so a tiny helper waits a few seconds and removes the folder
        subprocess.Popen(["cmd", "/c", f'ping -n 4 127.0.0.1 >nul & rmdir /s /q "{INSTALL_DIR}"'],
                         creationflags=0x08000000)
    return True


# ---------- display detection (brand, model, burn-in advice, presence sensor) ----------
# What follows is best-effort knowledge, written from the manufacturers' own manuals and support pages and
# from independent monitor reviews. It is a guide, never a guarantee - the manual for your exact model wins.
PNP_BRANDS = {"AUS": "ASUS", "ACI": "ASUS", "GSM": "LG", "SAM": "Samsung", "SEC": "Samsung", "DEL": "Dell",
              "DLL": "Dell", "PHL": "Philips", "MSI": "MSI", "GBT": "Gigabyte", "AOC": "AOC", "ACR": "Acer",
              "BNQ": "BenQ", "HWP": "HP", "HPN": "HP", "LEN": "Lenovo", "VSC": "ViewSonic", "ENC": "EIZO",
              "NEC": "NEC", "SNY": "Sony", "IVM": "iiyama"}

# Words people type that name a brand, and model-number patterns that give a brand away.
BRAND_WORDS = {"ASUS": "ASUS", "ROG": "ASUS", "PROART": "ASUS", "LG": "LG", "ULTRAGEAR": "LG", "SAMSUNG": "Samsung",
               "ODYSSEY": "Samsung", "MSI": "MSI", "DELL": "Dell", "ALIENWARE": "Dell", "PHILIPS": "Philips",
               "EVNIA": "Philips", "GIGABYTE": "Gigabyte", "AORUS": "Gigabyte", "AOC": "AOC", "AGON": "AOC",
               "ACER": "Acer", "PREDATOR": "Acer", "BENQ": "BenQ", "MOBIUZ": "BenQ", "HP": "HP", "OMEN": "HP",
               "LENOVO": "Lenovo", "VIEWSONIC": "ViewSonic", "EIZO": "EIZO", "SONY": "Sony", "CORSAIR": "Corsair",
               "XENEON": "Corsair"}
MODEL_FAMILIES = [("Dell", r"^AW\d{4}"), ("MSI", r"^(MPG|MAG|MD)\d{2,3}"), ("ASUS", r"^(PG|XG|PA|VG|VY|PB|MG)\d{2}"),
                  ("LG", r"^\d{2}G[A-Z]\d{2,3}"), ("Philips", r"^\d{2}M\d[A-Z]\d{4}"),
                  ("Gigabyte", r"^(FO|MO)\d{2}"), ("AOC", r"^AG\d{3}"), ("Samsung", r"^(LS)?\d{2}[A-Z]G\d{2}"),
                  ("Samsung", r"^G[5-9]\d[A-Z]{2}")]

# Model numbers (upper case, no spaces or dashes) of monitors known to use OLED / QD-OLED panels.
OLED_MODELS = {
    "ASUS": ("PG32UCDM", "PG32UCDP", "PG27UCWM", "PG34WCDN", "PG259QWS", "PG27AQDM", "PG27AQDP", "PG34WCDM",
             "PG39WCDM", "PG49WCD", "PG27UCDM", "XG27AQDMG", "XG27ACDMS", "XG27ACDNG", "PG42UQ", "PG48UQ", "PA32DC",
             "PA32UCDM"),
    "LG": ("27GR95QE", "45GR95QE", "32GS95UE", "39GS95QE", "34GS95QE", "39GX950B", "34GX90SB", "32GX870B",
           "45GX950A", "32HQ95QC",
           # LG's OLED monitors are the "…95…" ones (27GR95QE, 32GS95UE, 45GX950A, 32HQ95QC UltraFine OLED Pro);
           # its LCD UltraGears use other numbers (27GP850, 32GK95UF…).
           "GR95", "GS95", "GX95", "HQ95"),
    "Samsung": ("G80SD", "G81SF", "G60SD", "G61SD", "G85SB", "G95SC", "G93SC"),
    "Dell": ("AW3423DW", "AW3423DWF", "AW3225QF", "AW2725DF", "AW3425DW", "AW3425DWM", "AW2725Q", "AW3426DW",
             "AW3926QW"),
    "MSI": ("MPG321URX", "MPG271QRX", "MPG341CQR", "MPG341CQPX", "MPG491CQP", "MPG272URX", "MPG322UR", "MPG271QR",
            "MAG271QPX", "MAG341CQP", "MAG321UPX"),
    "Philips": ("27M2N8500", "34M2C8600", "49M2C8900", "27M4N8500V"),
    "Gigabyte": ("FO27Q3", "FO27Q5P", "FO32U2", "FO32U2P", "FO48U", "MO27Q28", "MO34WQC2"),
    "AOC": ("AG276QZD", "AG456UCZD", "AG326UD"),
}

# Built-in presence (proximity) sensors. "models" are confirmed in manuals, reviews or the maker's pages; the
# "series" text says where else the maker offers them, so the report can tell you to check your exact model.
SENSOR_INFO = {
    "ASUS": {"name": "Neo Proximity Sensor", "models": ("PG259QWS", "PG32UCDM3", "PG27UCWM", "PG34WCDN"),
             "series": "ROG Swift OLED and ProArt OLED monitors",
             "how": "ASUS lets you switch it on from the OLED Care section of the monitor's on-screen menu or "
                    "from ASUS DisplayWidget Center, and adjust how far away it detects you (newer models also "
                    "have Motion Sensitivity and an Auto Away Timer)."},
    "MSI": {"name": "AI Care Sensor", "models": ("MPG341CQR", "MPG271QR", "MPG322UR"),
            "series": "MSI's current QD-OLED monitors",
            "how": "It is OFF by default. In the monitor's menu open AI Navigator > AI Care Sensor and turn it on "
                   "(or use the MSI Gaming Intelligence app). Choose Monitor Mode (works with any PC or console) "
                   "or System Mode (Windows 11 presence sensing), then Wake on Approach, Lock on Leave or "
                   "Adaptive Dim and their timers. It sees you within about a 75 degree cone."},
    "Philips": {"name": "PowerSensor", "models": ("271P4", "272S4", "241B7", "346B1", "49B2U5900C", "49B2U6900CH",
                                                  "27M4N8500V"),
                "series": "many Philips business and Evnia monitors",
                "how": "Turn it on in the monitor's menu under PowerSensor, and if it doesn't notice you, raise "
                       "its setting (0-4, where 4 reaches furthest). The classic PowerSensor detects you roughly "
                       "30-100 cm in front of the screen and only works with the monitor in landscape. Newer "
                       "Evnia models use a camera-style presence sensor instead - check your manual."},
    "Acer": {"name": "proximity sensor", "models": ("PE320QX",), "series": "",
             "how": "Look for the proximity sensor setting in the monitor's on-screen menu."},
}

# What to switch on in the monitor's own on-screen menu (OSD), from the makers' manuals and support pages.
OSD_GUIDE = {
    "LG": {"open": "Open the monitor's menu with its joystick, or press the [OLED Care] button if your model has one.",
           "steps": ["OLED Care > Screen Move: turn it ON. LG's manual recommends it, and on some UltraGear OLED "
                     "models it is OFF by default.",
                     "OLED Care > Screen Saver: turn it ON, so the screen turns off when nothing moves.",
                     "OLED Care > Image Cleaning: run it by hand after a long session (it also starts by itself "
                     "after roughly 4 hours of use, when the monitor is on standby; about 10 minutes on the "
                     "45GR95QE).",
                     "OLED Care > Pixel Cleaning: a short clean (about a minute on the 45GR95QE) - run it if you "
                     "see lines or spots.",
                     "General > Automatic Standby: turn it on, so the monitor sleeps and can run its cleaning."],
           "note": "Menu names and times come from the 27GR95QE and 45GR95QE manuals; other LG models can differ."},
    "Samsung": {"open": "Open the menu (Home button or remote, then Menu), then General & Privacy > Panel Care.",
                "steps": ["Panel Care > Pixel Shift: leave it on (it isn't available on 2024 models).",
                          "Panel Care > Adjust Logo Brightness: set it to High, to dim logos and other static "
                          "bright shapes.",
                          "Panel Care > Pixel Refresh: run it when you stop using the monitor. It powers the screen "
                          "off for over an hour and a white line may show during it. Don't unplug the monitor.",
                          "Screen Optimization runs by itself after about 4 hours of use, once the monitor is off - "
                          "so leave it plugged in."],
                "note": "From Samsung's support pages for Odyssey OLED monitors; options differ by model and year."},
    "ASUS": {"open": "Press the monitor's 5-way joystick to open the menu, then open OLED Care.",
             "steps": ["OLED Care > Screen Saver: turn it on - it dims the screen when the picture stays the same.",
                       "OLED Care > Screen Move: turn it on and pick a movement level (this is pixel shift).",
                       "OLED Care > Pixel Cleaning: run it when you finish for the day (about 6 minutes; it starts "
                       "when the monitor is turned off, so don't unplug it). Set Pixel Cleaning Reminder to 2, 4 "
                       "or 8 hours.",
                       "OLED Care > Auto Logo Brightness, and Uniform Brightness in the Image menu: leave them on to "
                       "dim static logos and keep the brightness even.",
                       "The ASUS DisplayWidget Center program shows the same OLED Care settings on your PC."],
             "note": "From the ROG Swift OLED PG32UCDM and PG32UCDM3 user guides; other ASUS models vary."},
    "MSI": {"open": "Press the monitor's joystick (Navi key) to open the menu, then open OLED Care.",
            "steps": ["OLED Care > Pixel Shift: turn it on (Slow, Normal or Fast).",
                      "OLED Care > Static Screen Detection: turn it on - it dims the picture after it has stayed "
                      "still for a while.",
                      "OLED Care > Taskbar Detection: turn it on - it dims the taskbar area, a good partner for "
                      "this app's taskbar options.",
                      "OLED Care > Multi Logo Detection and Boundary Detection: turn them on to dim logos and "
                      "window edges.",
                      "OLED Care > Panel Protect: it runs by itself after about 4 hours of use when the monitor is "
                      "off or on standby. MSI recommends letting it run, so leave the monitor plugged in."],
            "note": "From MSI's MPG OLED user guides; names vary by model."},
    "Dell": {"open": "Press the joystick at the bottom of the monitor to open the Menu Launcher, then choose Menu.",
             "steps": ["Menu > Others > OLED Panel Maintenance > Pixel Refresh: it runs by itself after about 4 hours "
                       "of use when the monitor goes on standby or off (6 to 8 minutes, the power light blinks "
                       "green). Answer 'No, do it during monitor in Standby' if you're busy.",
                       "Menu > Others > OLED Panel Maintenance > Panel Refresh (if your model has it): a longer clean "
                       "(about an hour) that the monitor asks for after roughly 1,500 hours of use.",
                       "Watch the Panel Health dot in the Menu Launcher: green is fine, yellow suggests a Pixel "
                       "Refresh, red means a refresh is overdue.",
                       "Leave the monitor plugged in, and don't press the power button during a refresh."],
             "note": "From Dell's support pages for the Alienware AW3423DW, AW3423DWF and AW3225QF. Reviews found no "
                     "logo dimming, taskbar detection or screen saver on several of these models, so this app's "
                     "black screen, hidden icons and hidden taskbar matter even more here."},
    "Philips": {"open": "Press the joystick right to open the menu, then go to Setup > OLED Panel Care.",
                "steps": ["OLED Panel Care > Screen Saver: set it to Slow or Fast (never Off).",
                          "OLED Panel Care > Pixel Orbiting: set it to Slow, Normal or Fast (this is pixel shift).",
                          "OLED Panel Care > Pixel Refresh: the monitor asks for it after 4 hours of use (and again "
                          "every 2 hours) and runs it by itself at 16 hours - say yes when you stop for the day, and "
                          "don't unplug it.",
                          "Panel Refresh runs automatically after about 2,000 hours (on the 34M2C8600).",
                          "OLED Panel Care > Auto Warning: leave it on so the monitor reminds you."],
                "note": "From the Philips Evnia 34M2C8600 and 27M2N8500 user manuals; other models can differ."},
    "Gigabyte": {"open": "Press the Control button to open the Main menu, then move it left to open OLED Care.",
                 "steps": ["OLED Care > Settings > Pixel Shift: turn it on.",
                           "OLED Care > Settings > Static Control: turn it on - it lowers the brightness when the "
                           "picture stays still.",
                           "OLED Care > Settings > Sub-Logo Dim and Corner Dim: turn them on to dim logos and the "
                           "four corners.",
                           "OLED Care > Settings > Pixel Clean: Gigabyte recommends running it after more than 4 "
                           "hours of use (Start Cleaning, or Start Time Delay to do it later).",
                           "OLED Care > Status shows how long the screen has been used."],
                 "note": "From the AORUS FO32U2, FO32U2P and FO27Q3 user guide; other models can differ."},
}
# Naming patterns that give an OLED away: ASUS names OLED monitors like PG27AQDM, XG27ACDMS or PG32UCDM
# (the 'CD' / 'QD' before the last letters), which its LCD monitors don't use.
OLED_PATTERNS = [("ASUS", r"^(PG|XG|VG|PA)\d{2}[A-Z]{1,2}[CQ]D[A-Z]{0,3}$")]
GENERIC_OLED_TIPS = [
    "In the monitor's own menu, look for a section called OLED Care, Panel Care, OLED Panel Maintenance or Screen "
    "Maintenance.",
    "Turn on pixel shift (also called Screen Move, Screen Relocation or Pixel Orbiting) and any screen saver, static "
    "screen or logo dimming you find there.",
    "Leave the automatic cleaning alone so it can run: most makers switch it on for you after about four hours of use, "
    "once the monitor is off or in standby.",
    "A short clean (a few minutes) is fine once a day. A long refresh - Samsung, Dell and Philips offer one that takes "
    "about an hour - only when the monitor asks for it, usually after 1,500 to 2,000 hours of use.",
    "Never switch the monitor off or unplug it while a refresh is running. Start one when you're done for the day.",
    "Leave the monitor plugged in, and in standby overnight, so its automatic refresh can run. Don't switch it off "
    "at the wall.",
    "Keep brightness moderate and avoid leaving bright static windows on screen for hours.",
    "Most makers have a PC program for the same settings: ASUS DisplayWidget Center, LG OnScreen Control, MSI Gaming "
    "Intelligence, Dell Display Manager, Gigabyte Control Center, Philips SmartControl."]

# What this app can do for an OLED screen.
RECOMMENDED_OLED = {"enabled": True, "minutes": 2, "hide_icons": True, "taskbar_while_black": True,
                    "sleep_enabled": True, "sleep_minutes": 10, "auto_pause": True, "call_pause": True,
                    "media_pause": True}
# The theme is deliberately not in here: every theme but Paper is dark already, so there is nothing to recommend,
# and snapping someone's chosen colours back to plain grey while they are trying to look after their panel is rude.


def parse_edid(data):
    """Read a monitor's EDID block: brand code, model name, size, resolution, refresh rate, year. None if invalid."""
    data = bytes(data)
    if len(data) < 128 or data[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
        return None
    code = (data[8] << 8) | data[9]
    brand_code = "".join(chr(((code >> shift) & 0x1F) + 64) for shift in (10, 5, 0))
    info = {"brand_code": brand_code, "brand": PNP_BRANDS.get(brand_code, ""), "name": "", "serial_text": "",
            "product_code": data[10] | (data[11] << 8), "serial": int.from_bytes(data[12:16], "little"),
            "week": data[16], "year": 1990 + data[17], "width_cm": data[21], "height_cm": data[22],
            "width_px": None, "height_px": None, "hz": None, "hdr_min": None, "hdr_max": None}
    timing_hz = range_hz = None
    for offset in (54, 72, 90, 108):
        block = data[offset: offset + 18]
        if block[0] == 0 and block[1] == 0:  # a descriptor (name, serial, range limits)
            text = block[5:18].split(b"\n")[0].decode("ascii", "ignore").strip()
            if block[3] == 0xFC:
                info["name"] = text
            elif block[3] == 0xFF:
                info["serial_text"] = text
            elif block[3] == 0xFD:
                range_hz = block[6]  # highest vertical rate the monitor accepts
        elif info["width_px"] is None:  # a timing: the first one is the monitor's preferred mode
            clock = (block[0] | (block[1] << 8)) * 10000
            h_active = block[2] | ((block[4] & 0xF0) << 4)
            h_blank = block[3] | ((block[4] & 0x0F) << 8)
            v_active = block[5] | ((block[7] & 0xF0) << 4)
            v_blank = block[6] | ((block[7] & 0x0F) << 8)
            if clock and h_active and v_active:
                info["width_px"], info["height_px"] = h_active, v_active
                total = (h_active + h_blank) * (v_active + v_blank)
                if total:
                    timing_hz = round(clock / total)
    # the basic block can't describe e.g. 4K at 240 Hz, so trust whichever of the two numbers is higher
    info["hz"] = max([hz for hz in (timing_hz, range_hz) if hz] or [None])
    # extension blocks: the HDR block states the darkest and brightest picture the monitor aims for. OLED screens
    # say "almost zero" for the darkest, which LCDs can't.
    for ext in range(128, len(data) - 127, 128):
        block = data[ext: ext + 128]
        if block[0] != 0x02 or block[2] < 4:  # not a CTA-861 extension
            continue
        i, end = 4, min(block[2], 127)
        while i < end:
            tag, length = block[i] >> 5, block[i] & 0x1F
            payload = block[i + 1: i + 1 + length]
            if tag == 7 and len(payload) >= 6 and payload[0] == 6 and payload[3] and payload[5]:
                info["hdr_max"] = 50 * 2 ** (payload[3] / 32)
                info["hdr_min"] = info["hdr_max"] * (payload[5] / 255) ** 2 / 100
            i += 1 + length
    return info


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("DeviceName", wintypes.WCHAR * 32), ("DeviceString", wintypes.WCHAR * 128),
                ("StateFlags", wintypes.DWORD), ("DeviceID", wintypes.WCHAR * 128),
                ("DeviceKey", wintypes.WCHAR * 128)]


user32.EnumDisplayDevicesW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(DISPLAY_DEVICEW), wintypes.DWORD]
user32.EnumDisplayDevicesW.restype = wintypes.BOOL


def _active_monitors():
    """[(display name like '\\\\.\\DISPLAY2', monitor id), ...] for the monitors that are switched on right now."""
    pairs = []
    for adapter_index in range(64):  # bounded, so a misbehaving driver can never make this loop forever
        adapter = DISPLAY_DEVICEW()
        adapter.cb = ctypes.sizeof(adapter)
        if not user32.EnumDisplayDevicesW(None, adapter_index, ctypes.byref(adapter), 0):
            break
        if not adapter.StateFlags & 1:  # not attached to the desktop
            continue
        for monitor_index in range(16):
            monitor = DISPLAY_DEVICEW()
            monitor.cb = ctypes.sizeof(monitor)
            if not user32.EnumDisplayDevicesW(adapter.DeviceName, monitor_index, ctypes.byref(monitor), 0):
                break
            if monitor.StateFlags & 1:  # active
                pairs.append((adapter.DeviceName, monitor.DeviceID))
    return pairs


def active_monitor_ids():
    """Windows' ids of the monitors that are switched on right now, e.g. 'MONITOR\\GSM5B09\\{guid}\\0004'."""
    return [device_id for _, device_id in _active_monitors()]


def active_monitor_map():
    """{monitor id: display name such as '\\\\.\\DISPLAY2'} - ties each monitor to its Windows display."""
    return {device_id: name for name, device_id in _active_monitors()}


def read_display_edids():
    """The monitors that are connected and switched on right now, with their brand and model (from the monitor's
    own EDID data) matched to Windows' display number, real resolution and main-screen flag. Sorted by display number."""
    try:
        import winreg
    except ImportError:
        return []
    wanted = {}
    for device_id in active_monitor_ids():
        m = re.match(r"MONITOR\\([^\\]+)\\(.+)$", device_id, re.I)
        if m:
            wanted[(m.group(1).upper(), m.group(2).lower())] = device_id
    names = active_monitor_map()
    found, seen = [], set()
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Enum\DISPLAY")
    except OSError:
        return []
    with root:
        i = 0
        while True:
            try:
                model_key = winreg.EnumKey(root, i)
            except OSError:
                break
            i += 1
            try:
                model = winreg.OpenKey(root, model_key)
            except OSError:
                continue
            with model:
                j = 0
                while True:
                    try:
                        instance = winreg.EnumKey(model, j)
                    except OSError:
                        break
                    j += 1
                    try:
                        with winreg.OpenKey(model, instance) as inst:
                            driver = str(winreg.QueryValueEx(inst, "Driver")[0]).lower()
                        device_id = wanted.get((model_key.upper(), driver))
                        if wanted and device_id is None:
                            continue  # a monitor that was connected once but isn't now
                        with winreg.OpenKey(model, instance + "\\Device Parameters") as params:
                            edid = winreg.QueryValueEx(params, "EDID")[0]
                    except OSError:
                        continue
                    info = parse_edid(edid)
                    if info and (info["brand_code"], info["product_code"], info["serial"]) not in seen:
                        seen.add((info["brand_code"], info["product_code"], info["serial"]))
                        info["gdi"] = names.get(device_id, "") if device_id else ""
                        found.append(info)
    screens = {str(m.get("device", "")).lower(): m for m in list_monitors()}
    for info in found:  # use what Windows really shows (the EDID's 'preferred mode' is often not the current one)
        screen = screens.get(info.get("gdi", "").lower())
        match = re.search(r"(?i)DISPLAY(\d+)", info.get("gdi", ""))
        info["number"] = int(match.group(1)) if match else None
        info["primary"] = bool(screen and screen["primary"])
        if screen:
            info["width_px"], info["height_px"] = screen["w"], screen["h"]
    found.sort(key=lambda d: (d["number"] is None, d["number"] or 0))
    return found


def _norm(text):
    return re.sub(r"[^A-Z0-9]", "", str(text).upper())


def identify_brand(model_text, edid_brand=""):
    """The brand for a model you typed: from a brand word ('LG', 'ROG'), a known model number, or the pattern of the
    model number. Falls back to the brand Windows reported."""
    words = re.findall(r"[A-Z0-9]+", str(model_text).upper())
    for word in words:
        if word in BRAND_WORDS:
            return BRAND_WORDS[word]
    norm = _norm(model_text)
    for brand, fragments in OLED_MODELS.items():
        if any(_norm(fragment) in norm for fragment in fragments):
            return brand
    for word in words + [norm]:
        for brand, pattern in MODEL_FAMILIES:
            if re.match(pattern, word):
                return brand
    return edid_brand


def display_title(info, model_text=""):
    brand = info.get("brand") or f"Unknown brand ({info.get('brand_code', '?')})"
    name = (model_text or info.get("name") or "").strip()
    if not name:
        return f"{brand} (model code {info.get('product_code', 0):04X})"
    return name if name.upper().startswith(brand.upper()) else f"{brand} {name}"


def nits_text(value):
    """A brightness figure as a person reads it - including the tiny numbers an OLED's own data gives,
    which must not be rounded to '0.0001'."""
    if value is None:
        return "not stated"
    if value >= 1:
        return f"{value:.0f}"
    if value >= 0.01:
        return f"{value:.2f}"
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def display_signature(info):
    """A label that means one particular monitor: its make code and its model code together. Two identical
    monitors give the same label, which is right - identical models have identical panels."""
    return f"{info.get('brand_code', '')}{info.get('product_code', 0):04X}"


def clean_panel_overrides(raw):
    """The per-screen 'Its panel is' answers, keeping only this app's own words."""
    clean = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(key, str) and value in ("oled", "woled", "qd-oled", "lcd"):
                clean[key[:24]] = value
    return clean


def panel_mode(settings, info):
    """What you told this app about one particular screen: 'auto', 'oled' or 'lcd'."""
    return clean_panel_overrides(settings.get("panel_overrides")).get(display_signature(info), "auto")


def clean_screen_notes(raw):
    """The purchase dates and serial numbers you typed, each kept against the screen it was typed for. A date
    that is not a real day is forgotten rather than carried: the care log must never claim an age it cannot
    stand behind."""
    clean = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if not isinstance(key, str) or not isinstance(value, dict):
                continue
            bought = value.get("bought", "")
            serial = value.get("serial", "")
            # an older build saved the date exactly as it was typed; normalising it here means a date written
            # 06/12/2026 last week is still understood today, and one that was never a date is still forgotten
            bought = parse_bought_date(bought) if isinstance(bought, str) else ""
            serial = serial.strip()[:40] if isinstance(serial, str) else ""
            if bought or serial:
                clean[key[:24]] = {"bought": bought, "serial": serial}
    return clean


def short_date_day_first():
    """True when this PC's Windows writes dates day-first (06/12/2026 reading as 6 December), from its own
    short-date pattern - the same convention as the clock on the taskbar, which is how a person reads a date
    they wrote themselves down. Falls back to day-first when the pattern cannot be read."""
    try:
        size = kernel32.GetLocaleInfoW(0x400, 0x1F, None, 0)  # LOCALE_USER_DEFAULT, LOCALE_SSHORTDATE
        if not size:
            return True
        buf = ctypes.create_unicode_buffer(size + 1)
        kernel32.GetLocaleInfoW(0x400, 0x1F, buf, size + 1)
        pattern = buf.value
        d, m = pattern.find("d"), pattern.find("M")
        return True if d == -1 or m == -1 else d < m
    except Exception:
        return True


def parse_bought_date(text):
    """A date as a person writes it - ISO, or in the order this PC's Windows shows dates - as 'YYYY-MM-DD', or
    None when it is not a date. A slash order that could be read two ways follows the PC's own convention; one
    that cannot is settled by arithmetic alone, because a month is never 13."""
    text = str(text).strip()
    if not text:
        return None
    try:
        time.strptime(text, "%Y-%m-%d")
        return text
    except ValueError:
        pass
    parts = re.split(r"[/.]", text)
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    year = next((p for p in parts if len(p) == 4), None)
    others = [p for p in parts if len(p) != 4]
    if year is None or len(others) != 2:
        return None
    as_written, swapped = (others[0], others[1]), (others[1], others[0])
    tried = [as_written, swapped] if short_date_day_first() else [swapped, as_written]
    for first, second in tried:  # (day, month) pairs, in the PC's own order first
        try:
            time.strptime(f"{year}-{int(second):02d}-{int(first):02d}", "%Y-%m-%d")  # a real day, or ValueError
        except ValueError:
            continue
        return f"{year}-{int(second):02d}-{int(first):02d}"
    return None


def panel_age_months(bought, today=None):
    """Whole months between a 'YYYY-MM-DD' purchase date and today (or a given (year, month, day)), or None when
    the date is missing, unusable or in the future."""
    if not bought:
        return None
    try:
        year, month, day = (int(part) for part in bought.split("-"))
    except (ValueError, TypeError):
        return None
    ty, tm, td = time.localtime()[:3] if today is None else today
    months = (ty - year) * 12 + (tm - month)
    if td < day:
        months -= 1
    return months if months >= 0 else None


def age_words(months):
    """A whole number of months as a person reads it."""
    years, rest = divmod(months, 12)
    if not years:
        return "under a month" if rest == 0 else f"about {rest} month" + ("s" if rest > 1 else "")
    out = f"about {years} year" + ("s" if years > 1 else "")
    if rest:
        out += f" {rest} month" + ("s" if rest > 1 else "")
    return out


def clean_display_models(raw):
    """The model numbers you typed in, each kept against the screen it was typed for."""
    clean = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, str) and value.strip():
                clean[key[:24]] = value.strip()[:60]
    return clean


def panel_summary(displays, settings):
    """Every screen on one line: what this app treats it as, and how it knows. Used by the health check and the
    Details page, so a question like 'is it really detecting the panels?' can be answered from what's on screen."""
    if not displays:
        return "nothing has reported to Windows yet"
    words = {"oled": "OLED", "woled": "WOLED", "qd-oled": "QD-OLED", "lcd": "LCD", "unknown": "not sure"}
    label = {"oled": "an OLED", "woled": "a WOLED", "qd-oled": "a QD-OLED", "lcd": "an LCD",
             "unknown": "not sure what it is"}
    parts = []
    for info in displays:
        verdict = panel_verdict(info, info.get("name", ""), panel_mode(settings, info))
        reason = (verdict["detected_why"] if verdict["mode"] == "auto" else
                  f"you said it is {label[verdict['kind']]}; its own data says {label[verdict['detected']]}")
        parts.append(f"Display {info.get('number') or '?'} ({display_title(info)}) = "
                     f"{words[verdict['kind']]} ({reason})")
    return "; ".join(parts)


def detect_panel(info, model_text=""):
    """What Windows' own data says one monitor's panel is, with the reason: ('oled'|'lcd'|'unknown', why)."""
    text = model_text or info.get("name", "")
    model = _norm(text)
    if "OLED" in model:
        return "oled", "its own name says OLED"
    brand = info.get("brand", "")
    for owner in ([brand] if brand else list(OLED_MODELS)):
        for fragment in OLED_MODELS.get(owner, ()):
            if _norm(fragment) in model:
                return "oled", f"{fragment} is an OLED model from {owner}"
    for owner, pattern in OLED_PATTERNS:
        if brand in ("", owner):
            for word in re.findall(r"[A-Z0-9]+", str(text).upper()):
                if re.match(pattern, word):
                    return "oled", f"{word} follows {owner}'s naming for OLED monitors"
    hdr_min = info.get("hdr_min")
    if hdr_min is not None:
        if hdr_min <= 0.001:
            return "oled", (f"its own HDR data says its darkest picture is {nits_text(hdr_min)} nits, and only an "
                            "OLED gets that dark - a backlight, however good, cannot")
        if hdr_min >= 0.01:
            return "lcd", (f"its own HDR data says its darkest picture is {nits_text(hdr_min)} nits, which needs a "
                           "backlight behind the panel - that is an LCD")
    return "unknown", "it isn't in my list of OLED models and its data doesn't say"


# Which kind of OLED a model is, but only where the maker's own sheet says so: model word -> (kind, where it is
# written down). Kept short on purpose - a wrong panel type is worse than none - so a model only sits here when its
# maker states it (ASUS's spec sheets and press notes, Dell's Alienware sheets). A matched word must be a whole word
# of the model, so XG27AQDM does not steal XG27AQDMG's answer. Everything else stays 'an OLED', and the app says it
# will not guess which kind it is.
PANEL_KINDS = (
    ("XG27ACDMS", "qd-oled", "ASUS's spec sheet for this model"),
    ("XG27AQDMES", "qd-oled", "ASUS's spec sheet for this model"),
    ("XG27AQDMG", "woled", "ASUS's spec sheet for this model"),
    ("XG27AQDMGR", "woled", "ASUS's spec sheet for this model"),
    ("XG27AQDM", "woled", "ASUS's spec sheet for this model"),
    ("PG27AQDM", "woled", "ASUS's spec sheet for this model"),
    ("AW3423DW", "qd-oled", "Dell's own sheet for this model"),
    ("AW3423DWF", "qd-oled", "Dell's own sheet for this model"),
    ("AW3423DF", "qd-oled", "Dell's own sheet for this model"),
    ("AW3225QF", "qd-oled", "Dell's own sheet for this model"),
    ("AW2725DF", "qd-oled", "Dell's own sheet for this model"),
)


def panel_kind(model_text):
    """('woled'|'qd-oled'|'', where it is written down) for one model number, from PANEL_KINDS and nothing else."""
    words = {_norm(w) for w in re.findall(r"[A-Za-z0-9]+", str(model_text))}
    for fragment, kind, source in PANEL_KINDS:
        if _norm(fragment) in words:
            return kind, source
    return "", ""


def kind_words(kind):
    """The kind of OLED in the words a person reads, or '' for the kinds that are not OLED."""
    return {"woled": "WOLED", "qd-oled": "QD-OLED"}.get(kind, "")


def warranty_search_query(words):
    """The web search 'Look up warranty and RMA' opens: the maker's own support page for this brand and model. A
    search is used rather than a saved link because those pages move and differ by country - the search lands on
    the right one, a saved link lands on a 404."""
    words = str(words).strip()
    return f"{words} warranty RMA support" if words else "monitor warranty RMA dead pixels burn-in"


def panel_verdict(info, model_text="", mode="auto"):
    """One monitor, judged: what this app will treat it as, what Windows' data actually says, whether your own
    answer overrode that, and whether to show it the brand's OLED care steps."""
    detected, detected_why = detect_panel(info, model_text)
    if detected == "oled":  # which kind of OLED, if the maker's own sheet says so and no further
        kind_of, source = panel_kind(model_text or info.get("name", ""))
        if kind_of:
            detected_why = f"{detected_why} - and {source} names it a {kind_words(kind_of)}"
            detected = kind_of
    mode = mode if mode in ("oled", "woled", "qd-oled", "lcd") else "auto"
    kind = mode if mode != "auto" else detected
    forced = mode != "auto" and detected != "unknown" and mode != detected
    label = {"oled": "an OLED", "woled": "a WOLED", "qd-oled": "a QD-OLED", "lcd": "an LCD"}
    why = detected_why
    if forced:  # your answer wins, but the app says what it could read
        why = f"you said it is {label[mode]}, and this app follows you, although its data says {label[detected]}"
    return {"kind": kind, "detected": detected, "detected_why": detected_why, "why": why, "mode": mode,
            "forced": forced, "brand": info.get("brand", ""),
            "wants_care": kind in ("oled", "woled", "qd-oled") or (kind == "unknown" and mode != "lcd")}


def sensor_status(brand, model_text):
    """('yes' | 'maybe' | 'none', sensor info or None)."""
    entry = SENSOR_INFO.get(brand)
    if not entry:
        return "none", None
    model = _norm(model_text)
    if any(_norm(fragment) in model for fragment in entry["models"]):
        return "yes", entry
    return ("maybe" if entry["series"] else "none"), entry


def recommended_items(settings, taskbar_autohide, screen_count):
    """[(what, is it already on)] - the settings this app suggests for an OLED screen."""
    items = [("The screensaver is switched on", bool(settings["enabled"])),
             ("Black screen after 3 minutes or less of no activity", settings["minutes"] <= 3),
             ("Hide desktop icons while black", bool(settings["hide_icons"])),
             ("Hide the taskbar while black", bool(settings["taskbar_while_black"] or taskbar_autohide)),
             ("Always hide the taskbar (Taskbar & looks tab)", bool(taskbar_autohide)),
             ("Turn the display off after a while (Screensaver tab)", bool(settings["sleep_enabled"])),
             ("Don't black out during games, videos, calls or a running media app",
              bool(settings["auto_pause"] and (settings["call_pause"] or settings["media_pause"]))),
             ("This app is on a dark theme", bool(settings["dark_mode"]))]
    if screen_count > 1:
        items.append(("Black out all screens", bool(settings["black_all_screens"])))
    return items


def recommended_settings(screen_count):
    """The changes 'Apply recommended settings' makes."""
    changes = dict(RECOMMENDED_OLED)
    if screen_count > 1:
        changes["black_all_screens"] = True
    return changes


def osd_lines(brand, confirmed=True):
    """The brand's own on-screen-menu steps, as report lines ([] if I have none for this brand)."""
    guide = OSD_GUIDE.get(brand)
    if not guide:
        return []
    head = (f"ON THE MONITOR ITSELF - {brand}" if confirmed else
            f"ON THE MONITOR ITSELF - the usual {brand} OLED settings (your exact model may use different names)")
    lines = [head, f"  {guide['open']}"]
    lines += [f"  {number}. {step}" for number, step in enumerate(guide["steps"], 1)]
    if guide.get("note"):
        lines.append(f"  ({guide['note']})")
    return lines + [""]


def pick_model_target(displays, target=""):
    """Index of the display a typed model number is for: the Windows display number you chose, else the main
    screen, else the first one."""
    if str(target).strip().isdigit():
        for index, display in enumerate(displays):
            if display.get("number") == int(target):
                return index
    for index, display in enumerate(displays):
        if display.get("primary"):
            return index
    return 0


def build_display_report(displays, settings, taskbar_autohide, screen_count, model_override="",
                         per_screen_note=False):
    """The text shown on the Screens tab: every screen judged on its own, then the care steps for the screens that
    are OLED. Each screen is described by the model number typed for that screen, or by what Windows reported;
    `model_override` is the box's text, used only when Windows reported nothing at all."""
    models = clean_display_models(settings.get("display_models"))
    typed = model_override.strip()
    blind = not displays  # Windows told us nothing, so whatever you typed is all we have
    if blind and typed:
        displays = [{"brand_code": "", "brand": "", "name": "", "product_code": 0, "serial": 0, "year": 1990,
                     "number": None, "primary": True}]
    if not displays:
        return ("I couldn't read your monitor's details from Windows.\n\n"
                "Type the model number printed on the back of the monitor into the box above and I'll work from "
                "that, or choose OLED or LCD for that screen in 'Its panel is'.")
    lines, panels = [], []
    if per_screen_note:
        lines += ["Each screen is now worked out on its own, and each one has its own 'Its panel is' answer. An "
                  "earlier version of this app asked once for all your screens, so if it now calls one of them "
                  "wrong, choose that screen above and tell it.", ""]
    if blind:
        lines += [f"Windows hasn't reported any monitor, so this is worked out from the model number you typed: "
                  f"{typed}", ""]
    for index, original in enumerate(displays):
        info = dict(original)
        number = info.get("number") or index + 1
        signature = display_signature(info)
        own = models.get(signature) or (typed if blind else "")
        is_typed = bool(own)
        model_text = own or info.get("name", "")
        source = ""
        if is_typed:
            brand = identify_brand(own, info.get("brand", ""))
            if brand and brand != info.get("brand", ""):
                source = " - brand worked out from the model number you typed"
            info["brand"] = brand
        verdict = panel_verdict(info, model_text, panel_mode(settings, info))
        panels.append((number, info, model_text, verdict, is_typed))
        details = []
        if info.get("width_px"):
            details.append(f"{info['width_px']}x{info['height_px']}" + (f", up to {info['hz']} Hz" if info.get("hz") else ""))
        if info.get("width_cm") and info.get("height_cm"):
            details.append(f"{(info['width_cm'] ** 2 + info['height_cm'] ** 2) ** 0.5 / 2.54:.0f} inch")
        if info.get("year", 1990) > 1990:
            details.append(f"made {info['year']}")
        lines.append(f"DISPLAY {number}{' (main screen)' if info.get('primary') else ''}: "
                     f"{display_title(info, model_text)}{source}")
        if details:
            lines.append("  " + ", ".join(details))
        if info.get("hdr_min") is not None:
            lines.append(f"  Its own HDR data: darkest {nits_text(info['hdr_min'])} nits, brightest "
                         f"{nits_text(info.get('hdr_max'))} nits")
        if is_typed and _norm(model_text) != _norm(info.get("name", "")):
            lines.append(f"  Model number you typed for this screen: {model_text}")
        label = {"oled": "OLED - can suffer burn-in", "woled": "WOLED - an OLED, can suffer burn-in",
                 "qd-oled": "QD-OLED - an OLED, can suffer burn-in", "lcd": "LCD - doesn't suffer burn-in",
                 "unknown": "can't tell from its data - most screens are LCD"}[verdict["kind"]]
        lines.append(f"  Screen type: {label} ({verdict['why']})")
        if verdict["detected"] == "oled":
            lines.append("  Whether it is WOLED or QD-OLED this app will not guess - tell it in 'Its panel is' "
                         "above and the care advice sharpens.")
        elif verdict["detected"] == "woled":
            lines.append("  WOLED panels can show faint horizontal bands or patches in grey fields - the Screens "
                         "tab's 'Check for greyscale banding' shows them.")
        lines.append("")
    kinds = {p[3]["kind"] for p in panels}
    oled_family = kinds & {"oled", "woled", "qd-oled"}
    care = [p for p in panels if p[3]["wants_care"]]
    quiet = [f"Display {p[0]}" for p in panels if not p[3]["wants_care"]]
    guide_shown = set()
    if oled_family:
        lines += ["BURN-IN: OLED screens can keep a faint ghost of things that stay on screen for hours, such as the "
                  "taskbar, icons and window frames. Keeping the screen black while you're away, and hiding static "
                  "parts while you're there, is the best protection.", "",
                  "RECOMMENDED IN THIS APP"]
        lines += [f"  [{'on ' if done else 'off'}] {what}" for what, done in
                  recommended_items(settings, taskbar_autohide, screen_count)]
        lines += ["  Press 'Apply recommended settings' to switch the missing ones on.", ""]
    elif care:
        lines += ["I can't tell from its own data whether this screen is an OLED, and you haven't told me either way "
                  "(most screens are LCD, and LCD screens don't suffer burn-in). If it IS an OLED, choose it above and "
                  "set 'Its panel is' to OLED: you'll get this app's recommended settings and the menu steps for that "
                  "brand. The steps this app knows are below in the meantime.", ""]
    else:
        lines += ["None of these screens looks like an OLED, so you don't need the black screen to protect against "
                  "burn-in. Turning the display off after a while (Screensaver tab) still saves power.", ""]
    if quiet and care:
        joined = quiet[-1] if len(quiet) == 1 else ", ".join(quiet[:-1]) + " and " + quiet[-1]
        lines += [f"{joined}: no OLED care needed - this app reads "
                  f"{'them as LCD screens' if len(quiet) > 1 else 'it as an LCD screen'}, and LCD screens don't burn "
                  f"in. The menu steps below are for "
                  f"{'the other screen' if len(care) == 1 else 'the other screens'} only.", ""]
    for number, info, model_text, verdict, is_typed in panels:  # each brand's own menu steps, once per brand
        brand = info.get("brand", "")
        if brand in guide_shown or not verdict["wants_care"]:
            continue
        guide = osd_lines(brand, confirmed=verdict["kind"] in ("oled", "woled", "qd-oled"))
        if guide:
            lines += guide
            guide_shown.add(brand)
        else:
            lines += [f"I don't have {brand or 'this brand'}-specific menu steps for your monitor, so follow the "
                      "general guide below and your monitor's manual.", ""]
    if care:
        lines += ["OLED CARE IN GENERAL"] + [f"  - {tip}" for tip in GENERIC_OLED_TIPS] + [""]
    lines.append("PRESENCE SENSOR")
    shown = False
    for number, info, model_text, verdict, is_typed in panels:
        if not verdict["wants_care"]:  # a presence sensor is worth mentioning on a screen that needs burn-in care
            continue
        status, entry = sensor_status(info.get("brand", ""), model_text)
        title = display_title(info, model_text)
        if status == "yes":
            shown = True
            lines += [f"  Display {number} ({title}) has a built-in sensor - the {entry['name']} - that detects when "
                      "no one is at the screen and then dims or blacks it out. To turn it on and calibrate it, "
                      "follow the instructions for your exact brand and model in its manual.",
                      f"  {entry['how']}", ""]
        elif status == "maybe":
            shown = True
            lines += [f"  Display {number}: {info['brand']} offers a built-in sensor - the {entry['name']} - on "
                      f"{entry['series']}. It detects when no one is at the screen and dims or blacks it out. "
                      "Check whether your exact model has one (look for it in the on-screen menu or the manual). "
                      "If it does, follow the instructions for your exact brand and model to turn it on and "
                      "calibrate it.", f"  {entry['how']}", ""]
    if not shown:
        lines += ["  I don't have information about a presence sensor for this brand or model. If your monitor has "
                  "one, its manual will call it a presence, proximity or human sensor - follow the instructions for "
                  "your exact brand and model to turn it on and calibrate it. This app's idle timer does the same "
                  "job from the PC side.", ""]
    lines.append("This is a guide based on the makers' manuals and reviews. Your monitor's own manual is the final word - "
                 "press 'Look up my manual' to find it.")
    return "\n".join(lines)


# ---------- interface building blocks ----------
def pick_ui_family(root):
    """Use the Windows 11 interface font when it's installed, otherwise plain Segoe UI."""
    try:
        families = {name.lower() for name in tkfont.families(root)}
    except tk.TclError:
        return "Segoe UI"
    for name in ("Segoe UI Variable Text", "Segoe UI"):
        if name.lower() in families:
            return name
    return "Segoe UI"


class ToolTip:
    """A hover hint. Tk has none built in, and half of these settings need one sentence of explanation."""

    def __init__(self, widget, text):
        self.widget, self.text, self.window, self.job = widget, text, None, None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<Button-1>", self._hide, add="+")
        widget.bind("<FocusOut>", self._hide, add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self.job = self.widget.after(650, self._show)

    def _cancel(self):
        if self.job:
            self.widget.after_cancel(self.job)
            self.job = None

    def _show(self):
        self.job = None
        if self.window or not self.text or not self.widget.winfo_viewable():
            return
        theme = getattr(self.widget.winfo_toplevel(), "bd_theme", THEMES["dark"])
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
        self.window = tk.Toplevel(self.widget)
        self.window.wm_overrideredirect(True)
        self.window.wm_geometry(f"+{x}+{y}")
        self.window.attributes("-topmost", True)
        tk.Label(self.window, text=self.text, justify="left", wraplength=320, bg=theme["field"],
                 fg=theme["fg"], relief="flat", padx=10, pady=6,
                 highlightthickness=1, highlightbackground=theme["stroke"], font="TkDefaultFont").pack()

    def _hide(self, _event=None):
        self._cancel()
        if self.window:
            self.window.destroy()
            self.window = None


class Slider(tk.Frame):
    """A flat slider with a round knob and the value beside the name: Tk's own tk.Scale looks forty years old.
    Keeps tk.Scale's get()/set() so the settings code is unchanged, and calls on_change when you let go."""

    def __init__(self, parent, from_=0, to=100, value=None, resolution=1, label="", suffix="", on_change=None):
        super().__init__(parent)
        self.from_, self.to, self.resolution = from_, to, resolution
        self.suffix, self.on_change = suffix, on_change
        self._value = from_ if value is None else value
        self._dragging = False
        self.row = tk.Frame(self)
        self.row.pack(fill="x")
        self.name_label = tk.Label(self.row, text=label, anchor="w", justify="left", font="TkDefaultFont")
        self.name_label.pack(side="left")
        self.value_label = tk.Label(self.row, anchor="e", font="TkDefaultFont")
        self.value_label.pack(side="right")
        # A canvas asks for ten centimetres by default, which is wider than a card in a two-column tab: the slider
        # is packed to fill whatever the card gives it, so the only thing a big request does is force the window
        # wider than the settings in it need.
        self.canvas = tk.Canvas(self, width=170, height=26, highlightthickness=0, bd=0)
        self.canvas.pack(fill="x")
        self._set_value(self._value)  # also writes the number beside the name
        self.canvas.bind("<Configure>", lambda e: self._paint())
        self.canvas.bind("<Button-1>", self._pressed)
        self.canvas.bind("<B1-Motion>", self._dragged)
        self.canvas.bind("<ButtonRelease-1>", self._released)
        for key, step in (("<Left>", -1), ("<Down>", -1), ("<Right>", 1), ("<Up>", 1)):
            self.canvas.bind(key, lambda e, s=step: self._nudge(s))
        self.canvas.bind("<Next>", lambda e: self._nudge(10))
        self.canvas.bind("<Prior>", lambda e: self._nudge(-10))
        self.canvas.bind("<Home>", lambda e: self._set_value(self.from_))
        self.canvas.bind("<End>", lambda e: self._set_value(self.to))

    # -- the value --
    @property
    def value(self):
        return self._value

    def get(self):
        return int(self._value) if float(self.resolution).is_integer() else self._value

    def set(self, value):
        self._set_value(value)

    def _set_value(self, raw, notify=False):
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return
        steps = round((max(self.from_, min(self.to, number)) - self.from_) / self.resolution)
        value = self.from_ + steps * self.resolution
        self._value = int(value) if float(self.resolution).is_integer() else round(value, 4)
        self.value_label.config(text=f"{self._value}{self.suffix}")
        self._paint()
        if notify and self.on_change:
            self.on_change(self)

    # -- drawing --
    def _paint(self, _event=None):
        canvas = self.canvas
        canvas.delete("all")
        width = max(40, canvas.winfo_width())
        middle, theme = 13, getattr(self, "_theme", THEMES["dark"])
        left, right = 10, width - 10
        span = max(1, right - left)
        ratio = 0.0 if self.to == self.from_ else (self._value - self.from_) / (self.to - self.from_)
        knob = left + int(span * ratio)
        canvas.create_line(left, middle, right, middle, fill=theme["trough"], width=4, capstyle="round")
        canvas.create_line(left, middle, max(left, knob), middle, fill=theme["accent"], width=4, capstyle="round")
        radius = 8 if self._dragging else 7
        canvas.create_oval(knob - radius, middle - radius, knob + radius, middle + radius,
                           fill="#ffffff" if theme.get("dark") else theme["accent"],
                           outline=theme["accent"], width=2)

    # -- interaction --
    def _pressed(self, event):
        self._dragging = True
        self.canvas.focus_set()
        self._paint()
        self._value_at(event.x)

    def _dragged(self, event):
        self._value_at(event.x)

    def _released(self, _event):
        self._dragging = False
        self._paint()
        if self.on_change:
            self.on_change(self)

    def _value_at(self, x):
        width = max(40, self.canvas.winfo_width())
        span = max(1, (width - 20))
        ratio = min(1.0, max(0.0, (x - 10) / span))
        self._set_value(self.from_ + ratio * (self.to - self.from_))

    def _nudge(self, steps):
        self._set_value(self._value + steps * self.resolution, notify=True)

    # -- theming and scaling --
    def retheme(self, theme, scale):
        self._theme = theme
        self.configure(bg=theme["card"])
        self.row.configure(bg=theme["card"])
        self.canvas.configure(bg=theme["card"])
        size = max(8, round(10 * scale))
        self.name_label.configure(bg=theme["card"], fg=theme["fg"], font=ui_font(size))
        self.value_label.configure(bg=theme["card"], fg=theme["accent"], font=ui_font(size, "bold"))
        self._paint()


class Check(tk.Frame):
    """A checkbox: a rounded box with a check mark, drawn by us because Tk's own indicator is a box with an
    asterisk in it. Toggles the variable and calls command, exactly like ttk.Checkbutton, and takes part in
    keyboard focus: Tab to it, Space or Enter to tick it."""

    def __init__(self, parent, text, variable, command=None):
        super().__init__(parent)
        self.var, self.command, self._theme = variable, command, THEMES["dark"]
        self._hover = self._focus = False
        self.box = tk.Canvas(self, width=20, height=20, highlightthickness=0, bd=0, takefocus=True, cursor="hand2")
        self.box.pack(side="left", padx=(0, 10))
        self.text_label = tk.Label(self, text=text, anchor="w", justify="left", font="TkDefaultFont",
                                    cursor="hand2")
        self.text_label.pack(side="left", pady=2)
        for widget in (self, self.box, self.text_label):
            widget.bind("<Button-1>", self.toggle, add="+")
            widget.bind("<Enter>", self._enter, add="+")
            widget.bind("<Leave>", self._leave, add="+")
        self.box.bind("<FocusIn>", lambda e: self._set_focus(True), add="+")
        self.box.bind("<FocusOut>", lambda e: self._set_focus(False), add="+")
        self.box.bind("<space>", self.toggle, add="+")
        self.box.bind("<Return>", self.toggle, add="+")
        self.var.trace_add("write", lambda *_: self.paint())
        self.paint()

    # -- behaviour --
    def toggle(self, _event=None):
        self.box.focus_set()
        self.var.set(not self.var.get())
        if self.command:
            self.command()

    def _enter(self, _event=None):
        self._hover = True
        self.paint()

    def _leave(self, _event=None):
        self._hover = False
        self.paint()

    def _set_focus(self, state):
        self._focus = state
        self.paint()

    # -- drawing --
    def paint(self):
        t, checked = self._theme, bool(self.var.get())
        bg = self.cget("bg")  # the walker in apply_theme owns our background, we only copy it
        self.box.configure(bg=bg)
        self.text_label.configure(bg=bg, fg=t["fg"])
        self.box.delete("all")
        outline = t["accent"] if (checked or self._focus) else (t["fg"] if self._hover else t["trough"])
        fill = t["accent"] if checked else t["field"]
        corners = (8, 3, 12, 3, 17, 8, 17, 12, 12, 17, 8, 17, 3, 12, 3, 8)
        self.box.create_polygon(*corners, smooth=True, width=2, outline=outline, fill=fill)
        if checked:
            self.box.create_line(6.5, 10.5, 9, 13.5, 14, 6.5, width=2, fill=t["accent_fg"],
                                 capstyle="round", joinstyle="round")

    def retheme(self, theme, scale):
        self._theme = theme
        self.text_label.configure(font=ui_font(max(8, round(10 * scale))))
        self.paint()


# ---------- GUI ----------
class App:
    def __init__(self, root, start_minimized):
        self.root = root
        remove_flag(SHOW_FLAG)  # stale flags from a previous run must not close or re-open anything
        remove_flag(QUIT_FLAG)
        self.s = load_settings()
        if FROZEN and self.s["startup"]:  # make sure "Start with Windows" launches this exe, not the old script
            try:
                set_startup(True)
            except OSError:
                pass
        self.is_black = False
        self.minimised = []
        self.we_dir = None
        self._scan_time = -1e9
        self._game = None
        self.history = []          # [(time first seen, wallpapers)] - only recorded when it changes
        self._cfg_mtime = None
        self._last_sample = -1e9
        self._last_tb = -1e9
        self.test_end = 0.0        # when a 'Test now' run reverts by itself (0 = no test running)
        self.icons_hidden = False      # True while we are hiding the desktop icons
        self.taskbar_forced = False    # True while we are temporarily auto-hiding the taskbar
        self.black_since = 0.0
        self.display_is_off = False
        self.snooze_until = 0.0
        self.tray = None
        self.tray_queue = queue.Queue()
        self.sys_events = queue.Queue()      # 'lock' / 'unlock' / 'sleep' / 'resume' / 'displays' from Windows
        self._watching_events = False        # whether that listening window came up
        self._events_seen = {}               # what happened since this copy started (shown in Details)
        self._locked = False                 # is the workstation locked right now
        self._last_lock_check = -1e9
        self._clear_applied = self.s["taskbar_clear"]   # True while the taskbar is being kept transparent
        self._last_clear = -1e9
        self._fade_applied = self.s["taskbar_fade"]   # True while the whole taskbar is faded
        self._save_job = None
        self.scale = 1.0
        self._base_fonts = {}
        self._wraps = []
        self._check_plan = []          # the 'Check if it works' steps, run one per timer tick
        self._check_gaps = {"off": [], "on": []}
        self._ttb_plan = []            # the same check run through TranslucentTB's own settings file instead
        self._ttb_gaps = {"solid": [], "clear": []}
        self._ttb_restore = "clear"    # the desktop accent to put back when a TranslucentTB check ends
        self._ttb_reveal = False       # True while a check shows an auto-hidden bar for the measurement
        self._ttb_wait_left = 0        # half-second waits left for a just-started TranslucentTB to appear
        self._ttb_install_busy = False  # True while winget is installing TranslucentTB in a thread
        self._ttb_install_result = None  # (True/False, message) from that thread, picked up by the main loop
        self._check_applied = False
        self._check_reveal = False
        self._look_min = None          # most see-through bar reading so far (see clear_look_is_lost)
        self._look_ref = 0.0           # when that reading was taken
        self._look_last = -1
        self._tray_hwnd = None         # the window the effect was put on; a new one means Windows rebuilt the bar
        self.stats = load_stats()
        self._sess = {"on": 0.0, "black": 0.0}   # this session's totals
        self._last_stat_t = time.monotonic()
        self._last_stat_save = time.monotonic()
        self._cur_state = "on"
        self._state_start = time.monotonic()
        self._wp_cache = None
        self._wp_loaded = False       # the wallpaper list is filled the first time the first tab is shown
        self._wp_now = None            # what Wallpaper Engine last said the main screen is showing
        self._stop = threading.Event()
        self._remembered_title = "detecting..."
        self._clear_result = "not checked yet"
        self._fade_win = None          # the black overlay used for the gradual fade
        self._fade_start = 0.0
        self._cap_time = -1e9
        self._cap_app = None           # app currently using the microphone or camera
        self._update_result = None     # (release or None, why-not, manual) from the background ask to GitHub
        self._install_result = None    # what went wrong while downloading, if anything
        self._install_error = ""       # that, as far as the card is concerned
        self._update_done = ""         # the last handover, judged by the version actually running
        self._update_toasted = False   # that line has already been said out loud
        self._release = None           # the newer release we are telling the person about, or None
        self._update_busy = ""         # the step of a check or install that is happening right now
        self._update_error = ""        # why the last ask to GitHub failed
        self._health = ["Health check not run yet - press 'Run health check'."]
        self._health_done = False
        self._health_running = False
        self._last_health = time.monotonic()  # when it last ran: a [FAIL] taken at start must not stick all session
        self._warn_visible = False
        self._wp_queries = 0           # how many times Wallpaper Engine was asked what it shows (see Details)
        self._wp_last_query = "never"
        self._busy = False             # a game / fullscreen video / call is active
        self._text_cache = {}          # last text written to each label, so unchanged text is never rewritten
        self._last_accent = -1e9
        self._displays = []            # monitors read from Windows (brand, model, ...)
        self._displays_loaded = False
        self._model_job = None         # the pending 'you stopped typing' update
        self._showing_saved_model = False  # true while the box is filled from settings, not from your typing
        self._pattern = False          # the burn-in test pattern is covering a screen right now
        self._pattern_win = None       # the window it is drawn in
        self._pattern_plan = []        # the colours and seconds it is working through
        self._pattern_btn = None       # the button that started it, so it can say 'Stop' and then itself
        self._pattern_btn_text = ""    # what that button says when it is not stopping anything
        self._number_windows = []      # the 'which screen is which' windows
        root.title("OLED Screensaver")
        root.resizable(True, True)
        root.protocol("WM_DELETE_WINDOW", self.hide_window)  # X = hide, Quit button = exit
        try:
            self._displays = read_display_edids()
            self._displays_loaded = True
        except Exception:
            log_error("detecting the monitors")
        self.adopt_old_display_model()  # before the Screens tab is built: it shows one screen's model number
        self.build_ui()
        self.apply_scale()
        self.refit()
        self.restore_window_size()
        self.refresh_name()
        root.bind("<Configure>", self.on_resize)
        root.bind("<Escape>", lambda e: self.hide_window())  # Escape = out of the way, like the X
        self.resolve_we()
        self.start_wallpaper_watcher()
        self.restore()  # recover from a previous crash while black
        self.recover_ui()
        self.start_tray()
        self.start_windows_watch()
        if start_minimized:
            self.hide_window()
        if self.active_driver() == "windows":
            log(f"{APP_NAME} {APP_VERSION} started (driving Windows' own wallpaper)")
        else:
            log(f"{APP_NAME} {APP_VERSION} started (Wallpaper Engine: {self.we_dir})")
        self.finish_pending_update()  # did the version the last handover promised actually start? said before the
        self.run_health_check()       # health check reads it, because that is where a failed swap belongs
        self.refresh_update_card()
        if self.s["update_check"]:  # later, so the window is up before anything asks the internet a question
            self.root.after(12000, lambda: self.check_updates(manual=False))
        self.tick()

    def build_ui(self):
        """Build the window. Everything goes through the small helpers below (card, label, check, button, slider)
        so colours, spacing, hover states and tooltips are identical everywhere, and so a theme change only has
        to know about the handful of roles those helpers assign."""
        global UI_FAMILY
        UI_FAMILY = pick_ui_family(self.root)
        self._sliders, self._checks, self._tooltips, self._wraps = [], [], [], []
        self._whys, self._cards = [], []  # every 'Why?' link, and every card heading, so the self-test can measure them
        self._last_startup_check = 0.0
        self._fonts, self._font_bases = {}, {}
        self._toast = self._toast_job = self._save_toast = None
        self.scale = max(0.5, self.s["ui_scale"] / 100)
        t = self.theme = THEMES.get(self.s.get("theme"), THEMES["dark"])  # the pick list may not exist yet
        for name, family, size in (("TkDefaultFont", UI_FAMILY, 10), ("TkTextFont", UI_FAMILY, 10),
                                   ("TkMenuFont", UI_FAMILY, 10), ("TkHeadingFont", UI_FAMILY, 10),
                                   ("TkFixedFont", "Consolas", 10)):
            try:
                tkfont.nametofont(name).configure(family=family, size=size)
            except tk.TclError:
                pass
        self.root.configure(bg=t["bg"])

        body = self.body = tk.Frame(self.root, bg=t["bg"])
        body.pack(fill="both", expand=True)

        # ----- header: what the app is, what it is doing, and the one thing you might need in a hurry -----
        header = tk.Frame(body, bg=t["bg"])
        header.pack(fill="x")
        self.details_btn = self.button(header, "Details", self.show_details)
        self.details_btn.pack(side="right")
        self.warn_label = tk.Label(header, text="!  Problem - see Details", bg=t["bg"], fg=t["bad"],
                                   font=self._font_for(10, bold=True), cursor="hand2")
        # not packed here: update_warning packs it only while something is wrong, and a label packed at build
        # time and never unpacked is a problem report that cries wolf all session
        self.warn_label._bd_role = "bad"
        self.warn_label.bind("<Button-1>", lambda e: self.show_details())  # only shown when something is wrong
        self.title_label = tk.Label(header, text="OLED Screensaver", bg=t["bg"], fg=t["fg"],
                                   font=self._font_for(17, bold=True))
        self.title_label.pack(side="left")
        tk.Label(header, text=f"v{APP_VERSION}", bg=t["bg"], fg=t["muted"], font=self._font_for(10)).pack(side="left", padx=(8, 0), pady=(5, 0))

        state_row = tk.Frame(body, bg=t["bg"])
        state_row.pack(fill="x", pady=(10, 0))
        self.state_chip = tk.Label(state_row, text="Starting...", bg=t["card"], fg=t["muted"], relief="flat",
                                   padx=10, pady=3, font=self._font_for(10, bold=True))
        self.state_chip.pack(side="left")
        self.state_chip._bd_role = "keep"  # set_chip owns its colour
        self.name_var = tk.StringVar(value="Remembered wallpaper (main screen): detecting...")
        self.name_label = tk.Label(state_row, textvariable=self.name_var, bg=t["bg"], fg=t["muted"],
                                   font=self._font_for(10), anchor="w")
        self.name_label.pack(side="left", padx=(12, 0))
        self._wrap_to(self.name_label, self.name_label.master, False, 240)  # the pill and buttons share the header
        self.name_label._bd_role = "good"

        tabs = self.tabs = ttk.Notebook(body)
        tabs.pack(fill="both", expand=True, pady=(12, 0))
        self._tab_canvas, self._columns = {}, {}
        # Five places to look instead of nine: what the app does, how it looks, your screens, what it has done,
        # and the app itself. Details is not somewhere you browse - it is where a problem sends you - so it joins
        # the row only while you are reading it, and leaves again (see show_details and hide_details).
        self._pages = {name: self.scroll_tab(tabs, name) for name in
                       ("Screensaver", "Taskbar & looks", "Screens", "Stats", "App")}
        self._details_page = self.scroll_tab(tabs, "Details", shown=False)
        (main_tab, look_tab, display_tab, stats_tab, app_tab) = (inner for _holder, inner in self._pages.values())
        (self.screensaver_tab, self.look_tab, self.display_tab, self.stats_tab) = \
            (holder for holder, _inner in list(self._pages.values())[:4])
        self.details_tab = self._details_page[0]

        # ----- Screensaver tab: going black, and what happens while it is -----
        card = self.card(main_tab, "When to go black", column=0)
        self.enabled = tk.BooleanVar(value=self.s["enabled"])
        self.check(card, "Turn the screensaver on", self.enabled, self.on_change).pack(anchor="w")
        self.slider = self.slider_for(card, "Minutes of no activity", 1, 10, self.s["minutes"],
                                      on_change=self.on_change)
        self.slider.pack(fill="x", pady=(self.pixels(6), 0))
        self.why(card, "The black screen is a Wallpaper Engine wallpaper, so nothing about Windows' own screensaver "
                       "is touched, and your wallpaper comes straight back when you touch the mouse or press a key.")

        card = self.card(main_tab, "Leave it alone when I'm busy", column=0)
        self.auto_pause = tk.BooleanVar(value=self.s["auto_pause"])
        self.check(card, "Pause while gaming or watching video", self.auto_pause, self.on_change).pack(anchor="w")
        self.call_var = tk.BooleanVar(value=self.s["call_pause"])
        self.check(card, "Pause during calls (microphone or camera in use)", self.call_var,
                   self.on_change).pack(anchor="w", pady=(6, 0))
        self.media_var = tk.BooleanVar(value=self.s["media_pause"])
        self.check(card, "Hold off while a music or video app is running", self.media_var,
                   self.on_change).pack(anchor="w", pady=(6, 0))
        self.button(card, "Add programs...", self.edit_programs).pack(
            anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.why(card, "A game or a call is not walking away, and a screen going black in the middle of either is "
                       "worse than no protection at all. What counts as busy: a fullscreen program, a video playing, "
                       "a microphone or camera in use, a music or video player running, or anything you add "
                       "yourself. A player left running but paused counts too, the way a game on its menu does - "
                       "closing it is the way to say you are really away.")

        card = self.card(main_tab, "Fade and schedule",
                         "Both optional.", column=1)
        row = self.row(card)
        row.pack(anchor="w")
        self.fade_on = tk.BooleanVar(value=self.s["fade_enabled"])
        self.check(row, "Fade to black over", self.fade_on, self.on_change).pack(side="left")
        self.fade_secs = tk.IntVar(value=self.s["fade_seconds"])
        self.spin_for(row, self.fade_secs, 1, 10, 4).pack(side="left", padx=6)
        self.label(row, "seconds", muted=True).pack(side="left")
        self.sched_on = tk.BooleanVar(value=self.s["schedule_enabled"])
        self.check(card, "Use a schedule", self.sched_on, self.on_change).pack(anchor="w", pady=(10, 0))
        self.sched_modes = [("different", "Different timeout in these hours"), ("only", "Only in these hours")]
        self.sched_mode_var = tk.StringVar(value=next(
            (label for key, label in self.sched_modes if key == self.s["schedule_mode"]), self.sched_modes[0][1]))
        combo = self.combo_for(card, self.sched_mode_var, [label for _, label in self.sched_modes], self.on_change)
        combo.pack(fill="x", pady=(6, 0))
        row = self.row(card)  # times on one line, the timeout under it: all three side by side did not fit a column
        row.pack(anchor="w", pady=(self.pixels(6), 0))
        self.label(row, "From").pack(side="left")
        self.sched_start = tk.StringVar(value=self.s["schedule_start"])
        start_entry = self.entry_for(row, self.sched_start, 6)
        start_entry.pack(side="left", padx=6)
        self.label(row, "to").pack(side="left")
        self.sched_end = tk.StringVar(value=self.s["schedule_end"])
        end_entry = self.entry_for(row, self.sched_end, 6)
        end_entry.pack(side="left", padx=6)
        row = self.row(card)
        row.pack(anchor="w", pady=(self.pixels(4), 0))
        self.label(row, "timeout (min)").pack(side="left")
        self.sched_min = tk.IntVar(value=self.s["schedule_minutes"])
        sched_spin = self.spin_for(row, self.sched_min, 1, 60, 4)
        sched_spin.pack(side="left", padx=6)
        for widget in (start_entry, end_entry, sched_spin):
            widget.bind("<FocusOut>", lambda e: self.on_change())
            widget.bind("<Return>", lambda e: self.on_change())

        card = self.card(main_tab, "Windows' own screensaver",
                         ""
                         "Its settings, as they stand right now.", column=1)
        self.screensaver_note = self.label(card, "")
        self.screensaver_note.pack(anchor="w")
        self.screensaver_btn = self.button(card, "Turn Windows' screensaver off", self.on_screensaver_fix)
        self.screensaver_btn.pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.why(card, "Windows starts its own screensaver on the same idle clock this app uses and draws over the "
                       "black wallpaper, so the panel goes back to showing a picture - and the ones that hold a "
                       "still image or a clock are worse for an OLED than none. The button writes the same value the "
                       "Windows settings write, and remembers what was there so you can put it back.")
        self.refresh_screensaver_note()

        # ----- what comes back, and what happens while the screen is black -----
        card = self.card(main_tab, "What comes back",
                         "Wallpaper Engine keeps playing all the while, so this is what returns.", column=1)
        self.build_restore_picker(card)
        self.watch_var = tk.BooleanVar(value=self.s["watch_wallpaper"])
        watch = self.check(card, "Check what Wallpaper Engine shows in the background", self.watch_var,
                           self.on_change)
        watch.pack(anchor="w", pady=(10, 0))
        self.tip(watch, "Needed to remember the wallpaper to go back to. Turn it off if you notice flickering.")

        # ----- and the black screen itself -----
        card = self.card(main_tab, "While the screen is black",
                         "All of it is undone when you move the mouse.", column=0)
        self.restore_win = tk.BooleanVar(value=self.s["restore_windows"])
        self.check(card, "Restore windows when I come back", self.restore_win, self.on_change).pack(anchor="w")
        self.icons_var = tk.BooleanVar(value=self.s["hide_icons"])
        self.check(card, "Hide desktop icons", self.icons_var, self.on_change).pack(anchor="w", pady=(6, 0))
        self.tbblack_var = tk.BooleanVar(value=self.s["taskbar_while_black"])
        self.check(card, "Hide the taskbar", self.tbblack_var, self.on_change).pack(anchor="w", pady=(6, 0))
        row = self.row(card)
        row.pack(anchor="w", pady=(6, 0))
        self.sleep_on = tk.BooleanVar(value=self.s["sleep_enabled"])
        self.check(row, "Turn the display off after", self.sleep_on, self.on_change).pack(side="left")
        self.sleep_min = tk.IntVar(value=self.s["sleep_minutes"])
        spin = self.spin_for(row, self.sleep_min, 1, 240, 4)
        spin.pack(side="left", padx=6)
        self.label(row, "min", muted=True).pack(side="left")
        spin.bind("<FocusOut>", lambda e: self.on_change())
        spin.bind("<Return>", lambda e: self.on_change())
        self.why(card, "Black pixels still light up, so a panel that is switched off is properly resting. A display "
                       "woken from its own sleep takes a second or two, and Windows needs no administrator rights "
                       "to switch it.")

        # ----- Taskbar & looks tab -----
        card = self.card(look_tab, "This window",
                         "This window's own colours. What goes on your screen when it rests is black in every "
                         "in every theme.", column=0)
        self.theme_options = [(key, THEMES[key]["name"]) for key in THEME_ORDER]
        self.theme_var = tk.StringVar(value=self._theme_label(self.s["theme"]))
        self.combo_for(card, self.theme_var, [label for _, label in self.theme_options],
                       self.on_theme).pack(fill="x")
        self.scale_slider = self.slider_for(card, "Text size", 70, 200, self.s["ui_scale"], 10, "%", self.on_scale)
        self.scale_slider.pack(fill="x", pady=(10, 0))

        card = self.card(look_tab, "Taskbar",
                         ""
                         "Windows has no setting for a clear taskbar, so this app asks for it directly.", column=1)
        self.taskbar = tk.BooleanVar(value=taskbar_hidden())  # ticked if the taskbar is already auto-hidden
        self.check(card, "Hide the taskbar (auto-hide)", self.taskbar, self.on_taskbar).pack(anchor="w")
        self.clear_var = tk.BooleanVar(value=self.s["taskbar_clear"])
        clear_check = self.check(card, "Make the taskbar background clear", self.clear_var, self.on_clear_toggle)
        clear_check.pack(anchor="w", pady=(8, 0))
        self.tip(clear_check, "Strips away Windows' own taskbar material. Icons and clock stay sharp.")
        self.tint = self.slider_for(card, "Taskbar tint (0 = crystal clear)", 0, 100, self.s["taskbar_opacity"],
                                    1, "%", self.on_change)
        self.tint.pack(fill="x", pady=(8, 0))
        self.fade_var = tk.BooleanVar(value=self.s["taskbar_fade"])
        fade_check = self.check(card, "...and fade the whole taskbar (most see-through)", self.fade_var,
                                self.on_fade_toggle)
        fade_check.pack(anchor="w", pady=(8, 0))
        self.tip(fade_check, "Makes the entire taskbar window partly transparent - the see-through look, but the "
                             "icons and clock go faint as well.")
        self.fade_level = self.slider_for(card, "Taskbar visibility", 5, 100, self.s["taskbar_fade_level"],
                                          1, "%", self.on_change)
        self.fade_level.pack(fill="x", pady=(8, 0))
        self.button(card, "Check if it works", self.check_taskbar_clear).pack(
            anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.why(card, "Windows paints its own look back over the bar now and then - after an update, after sleep, "
                       "sometimes on its own - so the app keeps checking the bar on screen and asks again when "
                       "Windows has won.")
        self.clear_note = self.label(card, "", muted=True)
        self.clear_note.pack(anchor="w", pady=(6, 0))
        # Windows 11's bar is XAML-drawn inside Explorer, where the clear call above cannot reach: the honest
        # note and the hand-off button live here instead. Windows 10 machines keep the plain card.
        self._xaml_taskbar = taskbar_is_xaml()
        if self._xaml_taskbar:
            self.ttb_note = self.label(card, "", muted=True)
            self.ttb_note.pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
            self.ttb_button = self.button(card, "Use TranslucentTB", self.on_ttb_handoff)
            self.ttb_button.pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
            self.refresh_ttb_note()

        # ----- Screens tab -----
        card = self.card(display_tab, "Which screen")
        self.label(card, "Minimise windows on:").pack(anchor="w")
        self.display_options = self.minimise_options()
        device, label = next((o for o in self.display_options if o[0] == self.s["display"]), self.display_options[0])
        self.s["display"] = device
        self.display_var = tk.StringVar(value=label)
        combo = self.combo_for(card, self.display_var, [lbl for _, lbl in self.display_options], self.on_change)
        combo.pack(fill="x", pady=(4, 0))
        self.combo = combo  # the display drop-down; refresh_display_choices() and the theme both need it
        self.label(card, "Go black on:").pack(anchor="w", pady=(10, 0))
        self.all_var = tk.BooleanVar(value=self.s["black_all_screens"])
        self.black_screen_var = tk.StringVar(value=self.s["black_screen"])
        self._black_options = self.black_screen_options()
        self.black_var = tk.StringVar(value="")
        self.black_combo = self.combo_for(card, self.black_var, [lbl for _, lbl in self._black_options],
                                          self.on_black_choice)
        self.black_combo.pack(fill="x", pady=(4, 0))
        self.black_hint = self.label(card, "Press Test now (bottom of the window) to see which screen goes black.",
                                      muted=True)
        self.black_hint.pack(anchor="w", pady=(4, 0))
        self.button(card, "Show screen numbers", self.show_screen_numbers).pack(
            anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.why(card, "Windows numbers its screens (Display 1, Display 2, ...) and this app's drop-downs use those "
                       "numbers. This puts each screen's own number on that screen for a few seconds, so you can see "
                       "which is which before choosing one above.")

        card = self.card(display_tab, "My monitor",
                         "Choose a screen; this app works out what kind of panel it is and shows that maker's care "
                         "steps for it.")
        row = self.row(card)
        row.pack(fill="x")
        self.label(row, "This screen:").pack(side="left")
        self._target_options = [("", "Main screen")]
        self.target_var = tk.StringVar(value="Main screen")
        self.target_combo = self.combo_for(row, self.target_var, [lbl for _, lbl in self._target_options],
                                           self.on_target_screen)
        self.target_combo.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.tip(self.target_combo, "The screen that the next three settings, and 'Look up my manual', are about.")
        row = self.row(card)
        row.pack(fill="x", pady=(8, 0))
        self.label(row, "Its panel is:").pack(side="left")
        self.panel_modes = [("auto", "Work it out from the monitor"), ("woled", "WOLED"),
                            ("qd-oled", "QD-OLED"), ("oled", "OLED, don't know which"),
                            ("lcd", "LCD (IPS, VA or TN)")]
        self.panel_var = tk.StringVar(value=self.panel_modes[0][1])
        panel_combo = self.combo_for(row, self.panel_var, [label for _, label in self.panel_modes],
                                     self.on_panel_choice)
        panel_combo.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.tip(panel_combo, "This answer is only for the screen chosen above. Leave it on 'Work it out' unless this "
                              "app gets that one screen wrong - a monitor's own data doesn't always name the panel.")
        self.panel_note = self.label(card, "", muted=True)
        self.panel_note.pack(anchor="w", pady=(6, 0))
        row = self.row(card)
        row.pack(fill="x", pady=(8, 0))
        self.label(row, "Model number:").pack(side="left")
        self.display_model_var = tk.StringVar(value=self.s["display_model"])
        model_entry = self.entry_for(row, self.display_model_var)
        model_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
        model_entry.bind("<FocusOut>", lambda e: self.on_display_option())
        model_entry.bind("<Return>", lambda e: self.on_display_option())
        self.display_model_var.trace_add("write", self._model_typed)  # update while you type, no need to press Enter
        self.tip(model_entry, "The model number printed on the back of the screen chosen above. It sharpens the "
                              "advice: the app matches it against the OLED models it knows.")
        # the button goes under the box rather than beside it: entry plus button is wider than a half-width card
        self.button(card, "Find instructions", self.on_display_option).pack(
            anchor="w", pady=(self.pixels(4), 0))
        row = self.row(card)
        row.pack(fill="x", pady=(self.pixels(8), 0))
        self.label(row, "Bought on:").pack(side="left")
        self.bought_var = tk.StringVar()
        bought_entry = self.entry_for(row, self.bought_var)
        bought_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
        bought_entry.bind("<FocusOut>", lambda e: self.on_screen_notes())
        bought_entry.bind("<Return>", lambda e: self.on_screen_notes())
        self.tip(bought_entry, "When you bought the screen chosen above, written the way your Windows shows dates "
                               "- 2024-03-15 or 6/12/2024 or 12/6/2024, whichever order this PC uses. Most makers "
                               "count warranty from the purchase date, and any claim should carry it. The Stats "
                               "tab turns it into the panel's age.")
        row = self.row(card)
        row.pack(fill="x", pady=(self.pixels(8), 0))
        self.label(row, "Serial number:").pack(side="left")
        self.serial_var = tk.StringVar()
        serial_entry = self.entry_for(row, self.serial_var)
        serial_entry.pack(side="left", fill="x", expand=True, padx=(8, 0))
        serial_entry.bind("<FocusOut>", lambda e: self.on_screen_notes())
        serial_entry.bind("<Return>", lambda e: self.on_screen_notes())
        self.tip(serial_entry, "The serial printed on the back or shown in the maker's software. It stays in your "
                               "settings file next to the model number and never leaves this PC; the claim guide "
                               "on this tab says what to do with it.")

        card = self.card(display_tab, "Advice for this monitor")
        holder = self.row(card)
        holder.pack(fill="both", expand=True)
        self.display_text = self.text_box(holder, "TkDefaultFont")
        display_scroll = ttk.Scrollbar(holder, orient="vertical", command=self.display_text.yview)
        self.display_text.configure(yscrollcommand=display_scroll.set)
        self.display_text.pack(side="left", fill="both", expand=True)
        display_scroll.pack(side="right", fill="y")
        # one button per line: two side by side are wider than a half-width card once the Text size is turned up
        self.button(card, "Detect again", self.refresh_display_info).pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.button(card, "Look up my manual", self.lookup_manual).pack(anchor="w", pady=(self.pixels(4), 0))
        self.button(card, "Apply recommended settings", self.apply_recommended).pack(anchor="w",
                                                                                     pady=(self.pixels(4), 0))
        self.rest_note = self.label(card, "", muted=True)
        self.rest_note.pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.pattern_btn = self.button(card, "Check my panel for burn-in", self.start_burn_in)
        self.pattern_btn.pack(anchor="w", pady=(self.pixels(4), 0))
        self.banding_btn = self.button(card, "Check for greyscale banding", self.start_banding)
        self.banding_btn.pack(anchor="w", pady=(self.pixels(4), 0))
        self.dead_btn = self.button(card, "Look for dead pixels", self.start_dead_pixels)
        self.dead_btn.pack(anchor="w", pady=(self.pixels(4), 0))
        self.button(card, "Reset lit hours", self.reset_rest_hours).pack(anchor="w", pady=(self.pixels(4), 0))
        self.why(card, f"OLED panels can hold a faint image if the same things stay on screen for days. Most "
                       f"monitors run a 'pixel clean' or 'panel refresh' cycle from their own menu - your manual "
                       f"says when and how. This app counts how long each screen has been lit and says something "
                       f"at {REST_REMINDER_HOURS} hours. 'Check my panel for burn-in' covers the chosen screen "
                       f"with white, grey, red, green and blue for three seconds each: dark spots show on white, "
                       f"uneven patches on grey, and ghosts of static things in the colours. 'Check for "
                       f"greyscale banding' shows grey fields from dark to light: on a WOLED, faint horizontal "
                       f"bands or patches in them are the banding to look for. 'Look for dead pixels' goes "
                       f"through red, green, blue and white: a dead pixel stays black in all of them, a stuck one "
                       f"stays lit in a colour it does not match. None of the fields is black: on an OLED black "
                       f"is the pixels switched off, and what it would show is caught by the other fields - save "
                       f"for the rare pixel stuck lit in every subpixel at once. All three are a look, not a fix "
                       f"- the monitor's own cycle is the fix.")
        self.refresh_display_choices()

        card = self.card(display_tab, "Resolution and refresh",
                         "The resolution and refresh rate Windows is really running, against the most this screen "
                         "can do.")
        self.mode_note = self.label(card, "", muted=True)
        self.mode_note.pack(anchor="w")
        self.button(card, "Open display settings", self.open_display_settings_clicked).pack(
            anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.why(card, "These figures come from Windows' own list of modes for the screen, not from the monitor's "
                       "own data - a monitor's data does not always describe what the panel can really do. If "
                       "something here looks wrong, check it against Display settings first.")

        card = self.card(display_tab, "If something is found",
                         "What to do when burn-in, banding or dead pixels are really there.")
        self.label(card, "1. Run the monitor's pixel-clean cycle and check again: some retention fades, and what "
                         "is left is what you would claim.\n"
                         "2. Know which of the three it is - the checks above say - and count dead pixels if that "
                         "is it: many makers call a few of them within spec and not covered.\n"
                         "3. Write it down while you can: photos straight on and at arm's length, the date, the "
                         "model number and the serial.\n"
                         "4. Find the receipt and the warranty term. OLED panels are usually two or three years, "
                         "but the maker's own terms are the final word, and some exclude burn-in as misuse.\n"
                         "5. Bought from a retailer recently? Inside the return window that is usually quicker "
                         "than an RMA.", muted=True)
        self.button(card, "Look up warranty and RMA", self.lookup_warranty).pack(
            anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.why(card, "The button opens a web search for this screen's brand and model on the maker's own support "
                       "site, because those pages move and differ by country: a search lands on the right current "
                       "page, a saved link lands on a 404. Open an RMA from the maker's support page rather than a "
                       "forum thread - their published pixel policy is what decides a dead-pixel claim, and their "
                       "warranty terms decide whether burn-in is covered at all.")

        # ----- Stats tab -----
        # wide on purpose: the table's last column is mono text, and in a half-width card it wraps under its own
        # row instead of sitting beside it
        card = self.card(stats_tab, "Screen time", column="wide")
        self.stats_now = self.label(card, "")
        self.stats_now.pack(anchor="w")
        self.stats_view = self.label(card, "", mono=True)
        self.stats_view.pack(anchor="w", pady=(8, 0))
        self.stats_note = self.label(card, "Counts only while this app is running. 'Black' includes the time the "
                                           "display is switched off.", muted=True)
        self.stats_note.pack(anchor="w", pady=(8, 0))
        self.button(card, "Reset statistics", self.reset_stats).pack(anchor="w", pady=(10, 0))

        card = self.card(stats_tab, "Panel care log", column="wide")
        self.care_view = self.label(card, "", mono=True)
        self.care_view.pack(anchor="w")
        self.care_note = self.label(card, "Ages come from the 'Bought on' dates on the Screens tab; lit hours are "
                                          "this app's own count, reset by 'Reset lit hours'. The reminder at 250 "
                                          "hours is when a pixel-clean cycle is due.", muted=True)
        self.care_note.pack(anchor="w", pady=(8, 0))

        # ----- App tab -----
        card = self.card(app_tab, "Wallpaper app")
        self.label(card, "Drive the black screen with:").pack(anchor="w")
        self.driver_var = tk.StringVar(value=self._driver_label(self.s.get("wallpaper_driver", "auto")))
        driver_combo = self.combo_for(card, self.driver_var, DRIVER_LABELS, self.on_driver_change)
        driver_combo.pack(fill="x", pady=(4, 0))
        self.tip(driver_combo, "Auto-detect drives Wallpaper Engine when it is found, and Windows' own wallpaper "
                               "when it is not - so the protection works even without Wallpaper Engine. Windows "
                               "wallpaper mode blacks every screen at once; blacking one screen at a time is what "
                               "a wallpaper app is for.")
        self.driver_note = self.label(card, "", muted=True)
        self.driver_note.pack(anchor="w", pady=(6, 0))
        self.refresh_driver_note()
        self.label(card, "Folder (found automatically):").pack(anchor="w", pady=(8, 0))
        row = self.row(card)
        row.pack(fill="x", pady=(4, 0))
        self.path_var = tk.StringVar(value=self.s["we_dir"])
        self.entry_for(row, self.path_var).pack(side="left", fill="x", expand=True)
        self.button(row, "Browse", self.browse).pack(side="left", padx=(8, 0))
        self.we_get_btn = self.button(card, "Get Wallpaper Engine", self.get_wallpaper_engine)
        self.tip(self.we_get_btn, "Wallpaper Engine is a paid Steam app, so no script can install it for you: "
                                  "this opens the page where one click installs it. Run it as the same user as "
                                  "this app afterwards, and the app will find it itself.")
        self.refresh_we_get_button()
        self.startup = tk.BooleanVar(value=self.s["startup"])
        startup_check = self.check(card, "Start with Windows (minimised)", self.startup, self.on_change)
        startup_check.pack(anchor="w", pady=(10, 0))
        self.tip(startup_check, "Keeps the black-screen protection working after a restart - Windows updates "
                                "reboot the PC, which would otherwise leave the taskbar and screensaver off.")
        self.startup_note = self.label(card, "", role="bad")
        self.startup_note.pack(anchor="w", pady=(6, 0))

        card = self.card(app_tab, "On this PC")
        self.install_note = self.label(card, self.install_status_text(), muted=True)
        self.install_note.pack(anchor="w")
        # stacked, because two buttons side by side are wider than a half-width card once the Text size is up
        install_btn = self.button(card, "Install on this PC", self.install_clicked)
        install_btn.pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        uninstall_btn = self.button(card, "Uninstall", self.uninstall_clicked)
        uninstall_btn.pack(anchor="w", pady=(self.pixels(4), 0))
        if not FROZEN:  # installing needs the packaged .exe
            install_btn.state(["disabled"])
            uninstall_btn.state(["disabled"])

        # ----- still the App tab: your settings file, and updates -----
        card = self.card(app_tab, "Your settings file", column="wide")
        self.label(card, f"{APP_NAME}  -  version {APP_VERSION}  -  made by {APP_AUTHOR}").pack(anchor="w")
        self.label(card, f"Your settings live in {SETTINGS_FILE}", muted=True).pack(anchor="w", pady=(4, 0))
        row = self.row(card)
        row.pack(anchor="w", pady=(8, 0))
        self.button(row, "Export settings", self.export_settings).pack(side="left")
        self.button(row, "Import settings", self.import_settings).pack(side="left", padx=8)
        self.button(row, "Reset to defaults", self.reset_settings).pack(side="left")
        log_row = self.row(card)
        log_row.pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.log_btn = self.button(log_row, "Open log", self.open_log)
        self.log_btn.pack(side="left")
        self.tip(self.log_btn, "Opens the log file, and leaves a dated copy on your Desktop for anyone asking "
                               "for help to attach. The log is also under Details, while a problem is being read.")

        card = self.card(app_tab, "Updates", column="wide")
        self.update_note = self.label(card, f"You have version {APP_VERSION}.")
        self.update_note.pack(anchor="w")
        self.update_detail = self.label(card, "", muted=True)
        self.update_detail.pack(anchor="w", pady=(2, 0))
        row = self.row(card)
        row.pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.button(row, "Check now", lambda: self.check_updates(manual=True)).pack(side="left")
        self.whats_new_btn = self.button(row, "What's new", self.show_whats_new)
        self.whats_new_btn.pack(side="left", padx=8)
        self.install_btn = self.button(row, "Download and install", self.start_update, primary=True)
        self.install_btn.pack(side="left")
        self.update_on = tk.BooleanVar(value=self.s["update_check"])
        self.check(card, "Ask once a day whether there is a newer version", self.update_on,
                   self.on_change).pack(anchor="w", pady=(self.pixels(self.ROW_GAP), 0))
        self.why(card, "GitHub cannot send anything to this app, so the app asks GitHub instead: when it starts, and "
                       "then about once a day. What's new opens the notes written for that release, which are the "
                       "same words as in the changelog.\n\n"
                       "Installing downloads the zip, checks its SHA-256 against the one GitHub publishes for that "
                       "file, and unpacks it beside the program. Then this app closes and hands the last step to a "
                       "small script, which waits for it to close, moves the old folder aside, puts the new one in "
                       "its place, starts the app again, and deletes the old folder and itself. Your settings live "
                       "elsewhere (%APPDATA%) and are not touched.")

        # ----- Details page: added to the row of tabs only while a problem is being read -----
        card = self.card(self._details_page[1], "What this app can see",
                         "Everything here is also written to the log file.", column="wide")
        self.details_text = self.text_box(card, "TkFixedFont")
        self.details_text.pack(fill="both", expand=True)
        row = self.row(card)
        row.pack(fill="x", pady=(10, 0))
        self.button(row, "Refresh", self.refresh_details).pack(side="left")
        self.button(row, "Copy to clipboard", self.copy_details).pack(side="left", padx=8)
        self.button(row, "Run health check", self.run_health_check).pack(side="left")
        self.button(row, "Open log", self.open_log).pack(side="left", padx=8)

        # ----- always visible: what it's doing right now, and the three things you press -----
        status_row = tk.Frame(body, bg=t["bg"])
        status_row.pack(fill="x", pady=(12, 0))
        self.status = tk.Label(status_row, text="", bg=t["bg"], fg=t["fg"], justify="left", anchor="w",
                               font=self._font_for(10))
        self.status.pack(anchor="w")
        self._wrap_to(self.status, self.status.master, False, 40)
        self.status._bd_role = "muted"
        bottom = tk.Frame(body, bg=t["bg"])
        bottom.pack(fill="x", pady=(10, 0))
        self.quit_btn = self.button(bottom, "Quit", self.quit)
        self.quit_btn.pack(side="right")
        self.credit = tk.Label(bottom, text=f"Made by {APP_AUTHOR}", bg=t["bg"], fg=t["muted"],
                               font=self._font_for(9))
        self.credit.pack(side="right", padx=(0, 14))
        self.credit._bd_role = "muted"
        self.test_btn = self.button(bottom, "Test now", self.test_now, primary=True)
        self.test_btn.pack(side="left")
        self.snooze_btn = self.button(bottom, "Snooze 1h", self.toggle_snooze)
        self.snooze_btn.pack(side="left", padx=(8, 0))
        self.apply_theme()
        tabs.bind("<<NotebookTabChanged>>", self.on_tab_changed)
        self.root.bind_all("<MouseWheel>", self.on_wheel)

    def _page_size(self):
        """What a page asks the window to be, at the current Text size. Pages are deliberately wide enough for two
        easy columns, and they grow with the words rather than squeezing the columns - but never past the screen,
        because a page taller or wider than the screen scrolls instead."""
        wide = min(self.pixels(700), self.root.winfo_screenwidth() - 120)
        tall = max(280, min(self.pixels(640), self.root.winfo_screenheight() - 300))
        return wide, tall

    def scroll_tab(self, parent, name, shown=True):
        """One page of the notebook. Settings go in the inner frame; if they are taller than the window, the
        page scrolls instead of the window having to grow to the height of the longest tab. 'shown' False builds
        the page but leaves it out of the row of tabs, to be added when it is asked for."""
        t = self.theme
        holder = tk.Frame(parent, bg=t["bg"])
        if shown:
            self.tabs.add(holder, text=name)
        # Two columns of cards need a wide page, and a page tall enough that most tabs need no scrolling at all.
        wide, tall = self._page_size()
        canvas = tk.Canvas(holder, bg=t["bg"], highlightthickness=0, bd=0, takefocus=0, width=wide, height=tall)
        bar = ttk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        inner = tk.Frame(canvas, bg=t["bg"], padx=self.pixels(self.PAGE_PAD), pady=self.pixels(14))
        inner._bd_page = True  # a page: card() knows to give it two columns
        item = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.configure(yscrollcommand=bar.set)
        canvas.pack(side="left", fill="both", expand=True)

        def fit(_event=None):
            canvas.configure(scrollregion=canvas.bbox("all"))
            canvas.itemconfigure(item, width=canvas.winfo_width())
            if inner.winfo_reqheight() > canvas.winfo_height() + 1:  # only take space when it is needed
                bar.pack(side="right", fill="y", before=canvas)
            else:
                bar.pack_forget()
            self.need_wraps()  # a page only knows its real width once it is showing, and that is when to re-wrap

        inner.bind("<Configure>", fit)
        canvas.bind("<Configure>", fit)
        self._tab_canvas[str(holder)] = canvas
        return holder, inner

    def on_wheel(self, event):
        """The wheel scrolls the page you are looking at, wherever the pointer is - except inside a text box
        or a list, which scroll themselves. Over the row of tabs it moves between tabs instead."""
        if event.widget is self.tabs:  # the pointer is on the tab row
            step = 1 if event.delta < 0 else -1
            count = len(self.tabs.tabs())
            self.tabs.select((self.tabs.index("current") + step) % count)
            return
        widget = event.widget
        while widget is not None and widget is not self.root:
            if widget.winfo_class() in ("Text", "Listbox"):
                return
            widget = widget.master
        canvas = self._tab_canvas.get(self.tabs.select())
        if canvas:
            canvas.yview_scroll(int(-event.delta / 120), "units")

    # ---------- the handful of widget makers everything else is built from ----------
    def _font_for(self, size, bold=False, mono=False):
        """A named font, so changing the 'Text size' setting resizes every label at once."""
        key = (size, bool(bold), bool(mono))
        if key not in self._fonts:
            self._fonts[key] = tkfont.Font(family="Consolas" if mono else UI_FAMILY,
                                           size=size, weight="bold" if bold else "normal")
            self._font_bases[key] = size
        return self._fonts[key]

    # How far apart things sit. One place for these, because spacing chosen per widget is how a window ends up
    # looking uneven without anyone being able to say why.
    ROW_GAP, CARD_GAP, COLUMN_GAP, CARD_PAD = 8, 14, 14, 16
    PAGE_PAD, MAX_LINE = 18, 470  # a page's own margin, and the widest a line of prose should ever get

    def pixels(self, count):
        """Spacing in real pixels, grown or shrunk with the Text size setting."""
        return int(count * self.scale)

    def _card_of(self, widget):
        """The card a widget is inside - the padded frame, not a row within it - or None for a header label or a
        dialog's own frame."""
        while widget is not None and widget.master is not None:
            if getattr(widget, "_bd_card", False) and not getattr(widget, "_bd_row", False):
                return widget
            widget = widget.master
        return None

    def _text_room(self, parent, inset=0):
        """For a label made in 'parent': what its text has to fit inside, and how much of that it does not get.
        'frame' is the page (or the dialog's own frame) whose width the label follows - not the card, because a
        card's own width is decided from its text, which is what we are working out. 'wide' says whether the card
        spans the page or shares it with the column beside it."""
        card = self._card_of(parent)
        if card is not None:
            page = self._page_of(card)
            return page or card, getattr(card, "_bd_column", False), 2 * self.CARD_PAD + inset
        return parent, False, inset

    def _page_of(self, widget):
        """The scrollable page a widget is inside, or None (the header, a dialog)."""
        while widget is not None and widget.master is not None:
            if getattr(widget, "_bd_page", False):
                return widget
            widget = widget.master
        return None

    def _wrap_to(self, widget, frame, wide, inset):
        """Remember that 'widget' wraps inside 'frame' (a card's column, a whole page, or a dialog frame) less
        'inset' pixels; see update_wraps()."""
        self._wraps.append((widget, frame, wide, inset))

    def need_wraps(self):
        """Re-wrap the text once the pending geometry has settled. A page's cards are only given their width
        after the page itself is, so measuring during a Configure event reads the size from before the move."""
        if not getattr(self, "_wrap_job", None):
            self._wrap_job = self.root.after_idle(self._wrap_now)

    def _wrap_now(self):
        self._wrap_job = None
        try:
            self.update_wraps()
        except tk.TclError:  # the window was closed while this was waiting
            pass

    def _page_columns(self, page):
        """The two frames a page's cards sit in, made the first time a card asks for one. Two columns instead of
        one long stack: fewer scrolls, and the short cards stop leaving half the window empty."""
        key = str(page)
        if key not in self._columns:
            strip = tk.Frame(page, bg=self.theme["bg"])
            strip.pack(fill="x")
            frames = []
            # grid with one uniform group: pack shares out only the *spare* width, so two columns holding
            # different amounts of stuff come out different widths and the narrower one gets clipped. The gap is
            # split between the two so neither column's content is wider than the other's
            for index in (0, 1):
                strip.columnconfigure(index, weight=1, uniform="two-columns")
                col = tk.Frame(strip, bg=self.theme["bg"])
                col._bd_column = True
                half_gap = self.pixels(self.COLUMN_GAP) // 2
                col.grid(row=0, column=index, sticky="nsew",
                         padx=(0, half_gap) if index == 0 else (half_gap, 0))
                frames.append(col)
            self._columns[key] = (frames, [0])  # the counter is which column the next card goes in
        return self._columns[key]

    def card(self, parent, title=None, note=None, column=None):
        """A panel of settings with a heading. Returns the frame to pack controls into.

        Give it a page and it picks which of that page's two columns to fill next (or the one you name), so the
        cards read in order down the left and then down the right without anyone counting.

        'note' is for one short line saying what the card covers. Anything longer explains a setting rather than
        heading a card, and belongs behind why() - a card that opens with a paragraph makes you read three
        sentences before you can see what there is to change."""
        if getattr(parent, "_bd_page", False) and column != "wide":
            frames, counter = self._page_columns(parent)
            parent = frames[counter[0] % len(frames)] if column is None else frames[column]
            counter[0] += 1
        t = self.theme
        box = tk.Frame(parent, bg=t["card"], highlightthickness=1, highlightbackground=t["stroke"])
        box.pack(fill="x", pady=(0, self.pixels(self.CARD_GAP)))
        inner = tk.Frame(box, bg=t["card"], padx=self.pixels(self.CARD_PAD), pady=self.pixels(13))
        inner.pack(fill="x")
        inner._bd_card, inner._bd_column = True, getattr(parent, "_bd_column", False)
        heading = None
        if title:
            heading = self.label(inner, title, bold=True, size=11)
            heading.pack(anchor="w")
        if note:
            self.label(inner, note, muted=True, size=9).pack(anchor="w", pady=(2, self.pixels(4)))
        self._cards.append((box, heading))  # so a test can measure the heading's line and the card's width
        return inner

    def row(self, parent):
        """A horizontal strip inside a card (a checkbox with a number box next to it, a button group...)."""
        frame = tk.Frame(parent, bg=self.theme["card"] if getattr(parent, "_bd_card", False) else self.theme["bg"])
        frame._bd_card, frame._bd_row = getattr(parent, "_bd_card", False), True
        return frame

    def why(self, parent, text):
        """A card's explanation, behind one word. These sentences are worth reading - just not before the setting
        they describe - so the control comes first and 'Why?' opens the sentence underneath it."""
        strip = self.row(parent)
        strip.pack(anchor="w", pady=(self.pixels(5), 0))
        link = tk.Label(strip, text="Why?", bg=self.theme["card"], fg=self.theme["accent"],
                        font=self._font_for(9, bold=True), cursor="hand2")
        link._bd_role = "accent"
        link.pack(side="left")
        detail = self.label(parent, text, muted=True, size=9)
        box = {"open": False}

        def toggle():
            box["open"] = not box["open"]
            detail.pack_forget()
            if box["open"]:
                detail.pack(anchor="w", pady=(2, 0))
            link.config(text="Hide" if box["open"] else "Why?")

        link.bind("<Button-1>", lambda _event: toggle())
        self._whys.append((link, detail))
        return link

    def label(self, parent, text, muted=False, bold=False, size=10, mono=False, inset=0, role=None):
        """A label. Its text wraps to the width of the card or page it sits in; 'inset' is how much of that width
        something beside it takes - a checkbox's box, a button in the same row."""
        t = self.theme
        on_card = getattr(parent, "_bd_card", False)
        widget = tk.Label(parent, text=text, bg=t["card"] if on_card else t["bg"],
                          fg=t["muted"] if muted else t["fg"], font=self._font_for(size, bold, mono),
                          justify="left", anchor="w", wraplength=int(340 * self.scale))
        widget._bd_role = role or ("muted" if muted else "fg")
        frame, wide, room = self._text_room(parent, inset)
        self._wrap_to(widget, frame, wide, room)
        return widget

    def check(self, parent, text, var, command=None):
        widget = Check(parent, text, var, command)
        widget.retheme(self.theme, self.scale)
        self._checks.append(widget)
        # a tick's words have to wrap with the rest of the card, or one long sentence pushes the card past the
        # half of the window it was given; 46 px is the box itself and the gap beside it
        frame, wide, room = self._text_room(parent, 46)
        self._wrap_to(widget.text_label, frame, wide, room)
        return widget

    def button(self, parent, text, command, primary=False):
        on_card = getattr(parent, "_bd_card", False)
        style = ("Card.Primary.TButton" if on_card else "Primary.TButton") if primary else \
            ("Card.TButton" if on_card else "TButton")
        return ttk.Button(parent, text=text, command=command, style=style)

    def entry_for(self, parent, var, width=None):
        # an entry nobody gave a width defaults to thirty characters, which is wider than a card in a two-column
        # tab ever is; they are all packed to fill, so a small number only says what it asks for when there is no
        # room to spare
        return ttk.Entry(parent, textvariable=var, width=width if width is not None else 12)

    def combo_for(self, parent, var, values, command, width=10):
        # a drop-down asks for twenty characters unless told otherwise, which is wider than a column: packed to
        # fill, the small number here only says what it wants when the card is squeezed - it still shows the lot
        combo = ttk.Combobox(parent, textvariable=var, values=list(values), state="readonly", width=width)
        combo.bind("<<ComboboxSelected>>", lambda e: command())
        return combo

    def spin_for(self, parent, var, from_, to, width):
        spin = ttk.Spinbox(parent, from_=from_, to=to, width=width, textvariable=var, command=self.on_change)
        spin.bind("<FocusOut>", lambda e: self.on_change())
        spin.bind("<Return>", lambda e: self.on_change())
        return spin

    def slider_for(self, parent, label, from_, to, value, resolution=1, suffix="", on_change=None):
        slider = Slider(parent, from_=from_, to=to, value=value, resolution=resolution, label=label,
                        suffix=suffix, on_change=on_change)
        slider.retheme(self.theme, self.scale)
        self._sliders.append(slider)
        return slider

    def text_box(self, parent, font):
        t = self.theme
        # width is in characters, so a big number would make the box set the window's minimum size - and grow the
        # window's minimum every time the Text size is turned up. These boxes are packed to fill, so the number
        # only needs to be enough to read one short line when there is no room at all.
        box = tk.Text(parent, wrap="word", width=16, height=9, font=font, relief="flat", highlightthickness=1,
                      highlightbackground=t["stroke"], bg=t["field"], fg=t["fg"], insertbackground=t["fg"],
                      padx=10, pady=8, spacing2=2)
        return box

    def tip(self, widget, text):
        self._tooltips.append(ToolTip(widget, text))

    CHIP_COLOUR = {"run": "good", "black": "accent", "paused": "warn", "off": "muted", "error": "bad"}

    def set_chip(self, text, kind):
        """The coloured pill in the header: the app's state at a glance, from across the room. Its colour is one of
        the theme's, so a theme change shows up here as well (see refresh_chip). The words are kept as a plain
        string too, because the tray's thread reads them and must not touch a Tk widget (see _tray_hint)."""
        self._chip_kind = kind
        self._chip_text = text
        self.set_text(self.state_chip, text)
        self.state_chip.config(fg=self.theme[self.CHIP_COLOUR.get(kind, "muted")])

    def refresh_chip(self):
        """Say the pill's current state again in the current theme's colour. The widget walker skips this label's
        colour on purpose, so after a theme change it has to be asked for itself."""
        self.set_chip(getattr(self, "_chip_text", ""), getattr(self, "_chip_kind", "off"))

    # the pill says in one word what the status line says in a sentence: (start of status) -> (word, colour)
    CHIP_BY_STATUS = (("display is off", ("Display off", "black")), ("screen is black", ("Screen black", "black")),
                      ("test:", ("Testing", "black")), ("fading", ("Fading", "black")),
                      ("snoozed", ("Snoozed", "paused")), ("paused", ("Paused", "paused")),
                      ("outside your schedule", ("Off schedule", "off")), ("disabled", ("Off", "off")),
                      ("wallpaper engine not found", ("Needs setup", "error")),
                      ("couldn't", ("Problem", "error")), ("error", ("Problem", "error")),
                      ("windows didn't", ("Problem", "error")))

    def set_status(self, text):
        self.set_text(self.status, text)
        head = text.lower()
        for start, chip in self.CHIP_BY_STATUS:
            if head.startswith(start):
                self.set_chip(*chip)
                return
        if head.startswith("idle "):
            self.set_chip("Watching", "run")
        elif not head:
            self.set_chip("Starting...", "off")

    def _theme_label(self, key):
        """What the pick list calls a theme, or the plain dark one if the name is not known to this version."""
        return THEMES[key]["name"] if key in THEMES else THEMES["dark"]["name"]

    def _theme_key(self):
        """Which theme the Taskbar & looks tab's list is pointing at, or the one in the settings before that list exists."""
        if not hasattr(self, "theme_var"):
            return self.s["theme"] if self.s.get("theme") in THEMES else "dark"
        return next((key for key, label in self.theme_options if label == self.theme_var.get()), "dark")

    def on_theme(self):
        """A theme is picked: recolour the window straight away so it is seen, then save it like any other setting."""
        self.apply_theme()
        self.on_change()

    def apply_theme(self):
        """Recolour the whole window from the current theme. ttk widgets are handled by the style table below;
        plain Tk widgets are walked, and each one carries a small role name (_bd_role) saying which of the
        theme's colours belongs to it, so no individual widget is named here."""
        key = self._theme_key()
        t = self.theme = THEMES[key]
        self.root.bd_theme = t  # tooltips read their colours from here when they appear
        self.root.configure(bg=t["bg"])
        self._style(t)
        self._recolour(self.root, t["bg"], t["fg"])
        for widget in self._sliders + self._checks:
            widget.retheme(t, self.scale)
        for opt, val in (("*TCombobox*Listbox.background", t["field"]), ("*TCombobox*Listbox.foreground", t["fg"]),
                         ("*TCombobox*Listbox.selectBackground", t["accent"]),
                         ("*TCombobox*Listbox.selectForeground", t["accent_fg"])):
            self.root.option_add(opt, val)  # the drop-down list of a combobox is a plain Tk listbox
        set_titlebar_dark(self.root, t["dark"])
        set_window_icon(self.root, key, t)  # the window's icon follows the theme out of the window too
        self.refresh_tray()  # the theme carries on out to the tray icon, not just inside this window
        self.refresh_chip()

    def _style(self, t):
        """Every ttk colour and size, in one place."""
        style = ttk.Style(self.root)
        style.theme_use("clam")  # the only built-in theme that allows full recolouring
        normal = ui_font(max(8, round(10 * self.scale)))
        style.configure(".", background=t["bg"], foreground=t["fg"], fieldbackground=t["field"],
                        bordercolor=t["stroke"], lightcolor=t["bg"], darkcolor=t["bg"], troughcolor=t["trough"],
                        focuscolor=t["accent"], font=normal)
        # tabs: a flat row of words; the chosen one sits on the card colour instead of being a raised bevel
        style.configure("TNotebook", background=t["bg"], bordercolor=t["bg"], borderwidth=0, tabmargins=(0, 0, 0, 0))
        style.configure("TNotebook.Tab", background=t["bg"], foreground=t["muted"], padding=(13, 8),
                        borderwidth=0, lightcolor=t["bg"], darkcolor=t["bg"], bordercolor=t["bg"],
                        font=ui_font(max(8, round(10 * self.scale)), "bold"))
        style.map("TNotebook.Tab", background=[("selected", t["card"])], foreground=[("selected", t["fg"])],
                  bordercolor=[("selected", t["card"])], expand=[("selected", [])])
        # checkboxes and buttons come in two flavours: on the window, and inside a card
        for base in ("", "Card."):  # buttons look the same on the window and inside a card
            style.configure(base + "TButton", background=t["button"], foreground=t["fg"], borderwidth=0,
                            relief="flat", padding=(13, 7), focuscolor=t["hover"])
            style.map(base + "TButton", background=[("active", t["hover"]), ("pressed", t["trough"]),
                                                    ("disabled", t["button"])],
                      foreground=[("disabled", t["muted"])])
            style.configure(base + "Primary.TButton", background=t["accent"], foreground=t["accent_fg"],
                            borderwidth=0, relief="flat", padding=(17, 7), focuscolor=t["accent"])
            style.map(base + "Primary.TButton", background=[("active", lighten(t["accent"], 0.18)),
                                                            ("pressed", lighten(t["accent"], -0.18)),
                                                            ("disabled", t["trough"])],
                      foreground=[("disabled", t["muted"])])
        style.configure("TEntry", fieldbackground=t["field"], foreground=t["fg"], insertcolor=t["fg"],
                        bordercolor=t["stroke"], padding=6, relief="flat")
        style.map("TEntry", bordercolor=[("focus", t["accent"])])
        style.configure("TSpinbox", fieldbackground=t["field"], foreground=t["fg"], insertcolor=t["fg"],
                        background=t["button"], arrowcolor=t["fg"], bordercolor=t["stroke"], padding=6,
                        relief="flat", arrowsize=11)
        style.map("TSpinbox", bordercolor=[("focus", t["accent"])])
        style.configure("TCombobox", fieldbackground=t["field"], background=t["button"], foreground=t["fg"],
                        arrowcolor=t["fg"], bordercolor=t["stroke"], padding=6, relief="flat", arrowsize=13)
        style.map("TCombobox", fieldbackground=[("readonly", t["field"])], foreground=[("readonly", t["fg"])],
                  selectbackground=[("readonly", t["field"])], selectforeground=[("readonly", t["fg"])],
                  bordercolor=[("focus", t["accent"]), ("readonly", t["stroke"])], arrowcolor=[("pressed", t["accent"])])
        # A scrollbar you cannot see or hit is worse than none. In Tk's 'clam' theme the arrow size is what sets
        # the bar's thickness, so the arrows are painted the same colour as the trough - invisible - and the size
        # is left at the eleven pixels that make the thumb wide enough to press.
        style.configure("TScrollbar", background=t["trough"], troughcolor=t["bg"], bordercolor=t["bg"],
                        arrowcolor=t["bg"], relief="flat", borderwidth=0, arrowsize=max(8, self.pixels(10)),
                        sliderrelief="flat")
        style.map("TScrollbar", background=[("active", t["hover"])])
        # the arrow elements take their colour from the bar itself, which would leave two grey blocks at either
        # end; painted the trough colour they disappear, and the wheel or the thumb does the scrolling anyway
        for part in ("uparrow", "downarrow"):
            style.configure(f"Vertical.Scrollbar.{part}", background=t["bg"], arrowcolor=t["bg"], borderwidth=0,
                            relief="flat")
            style.map(f"Vertical.Scrollbar.{part}", background=[("active", t["bg"])])
        style.configure("TFrame", background=t["bg"])
        style.configure("TLabel", background=t["bg"], foreground=t["fg"])

    def _colour_for(self, role, fallback):
        """The colour a widget with this role should have in the current theme."""
        if role in ("", "fg"):
            return self.theme["fg"]
        return self.theme.get(role, fallback)

    def _recolour(self, parent, bg, fg):
        """Apply the theme to every plain Tk widget, passing the right background down from parent to child."""
        t = self.theme
        for widget in parent.winfo_children():
            if widget.winfo_name().startswith("popdown"):
                continue  # a combobox drop-down: option_add covers it, recolouring it here would fight Tk
            on_card = getattr(widget, "_bd_card", False)
            child_bg, child_fg = (t["card"], t["fg"]) if on_card else (bg, fg)
            try:
                kind = widget.winfo_class()
                if kind == "Frame":
                    widget.configure(bg=child_bg)
                elif kind == "Label":
                    role = getattr(widget, "_bd_role", "")
                    widget.configure(bg=child_bg)
                    if role != "keep":
                        widget.configure(fg=self._colour_for(role, child_fg))
                elif kind == "Text":
                    widget.configure(bg=t["field"], fg=t["fg"], insertbackground=t["fg"],
                                     highlightbackground=t["stroke"], selectbackground=t["accent"],
                                     selectforeground=t["accent_fg"])
                elif kind == "Listbox":
                    widget.configure(bg=t["field"], fg=t["fg"], highlightthickness=0,
                                     selectbackground=t["accent"], selectforeground=t["accent_fg"])
            except tk.TclError:
                pass  # thrown away while we were walking
            self._recolour(widget, child_bg, child_fg)

    def toast(self, text, ms=1900):
        """A small note near the bottom-right corner that goes away by itself: proof the app did something."""
        if self._toast:
            self._kill_toast()
        t = self.theme
        win = self._toast = tk.Toplevel(self.root)
        win.wm_overrideredirect(True)
        win.attributes("-topmost", True)
        tk.Label(win, text=text, bg=t["card"], fg=t["fg"], padx=14, pady=8, relief="flat", font=self._font_for(10, True),
                 highlightthickness=1, highlightbackground=t["stroke"]).pack()
        win.bind("<Button-1>", lambda e: self._kill_toast())  # click it away
        win.update_idletasks()
        x = self.root.winfo_rootx() + self.root.winfo_width() - win.winfo_reqwidth() - 26
        y = self.root.winfo_rooty() + self.root.winfo_height() - win.winfo_reqheight() - 58
        win.wm_geometry(f"+{max(x, self.root.winfo_rootx() + 8)}+{max(y, self.root.winfo_rooty() + 8)}")
        self._toast_job = self.root.after(ms, self._kill_toast)

    def _kill_toast(self):
        if self._toast_job:
            self.root.after_cancel(self._toast_job)
            self._toast_job = None
        if self._toast:
            try:
                self._toast.destroy()
            except tk.TclError:
                pass
            self._toast = None

    def flash_saved(self):
        """Settings are written the moment you change them; say so once you have stopped fiddling."""
        if self._save_toast:
            self.root.after_cancel(self._save_toast)
        self._save_toast = self.root.after(800, lambda: self.toast("Saved"))

    def on_taskbar(self):
        want = self.taskbar.get()
        try:
            set_taskbar_hidden(want)
            time.sleep(0.3)  # give Explorer a moment to apply it
        except Exception as e:
            self.set_status(f"Couldn't change the taskbar: {e}")
        actual = taskbar_hidden()
        self.taskbar.set(actual)  # always show what Windows really has
        if actual != want:
            self.set_status("Windows didn't change the taskbar setting.")

    def on_change(self):
        device = next((d for d, lbl in self.display_options if lbl == self.display_var.get()), "all")
        sched_start = self._time_from(self.sched_start, self.s["schedule_start"])
        sched_end = self._time_from(self.sched_end, self.s["schedule_end"])
        theme = self._theme_key()
        self.s.update(minutes=int(self.slider.get()), enabled=self.enabled.get(),
                      we_dir=self.path_var.get().strip(), startup=self.startup.get(),
                      display=device, restore_windows=self.restore_win.get(),
                      auto_pause=self.auto_pause.get(), theme=theme,
                      dark_mode=bool(THEMES[theme]["dark"]),  # kept for settings files written by older versions
                      hide_icons=self.icons_var.get(), taskbar_while_black=self.tbblack_var.get(),
                      sleep_enabled=self.sleep_on.get(), sleep_minutes=self._sleep_minutes(),
                      taskbar_clear=self.clear_var.get(), taskbar_opacity=int(self.tint.get()),
                      taskbar_fade=self.fade_var.get(), taskbar_fade_level=int(self.fade_level.get()),
                      call_pause=self.call_var.get(), media_pause=self.media_var.get(),
                      fade_enabled=self.fade_on.get(),
                      fade_seconds=self._int_from(self.fade_secs, 1, 10, self.s["fade_seconds"]),
                      schedule_enabled=self.sched_on.get(), schedule_mode=self._sched_mode_key(),
                      schedule_start=sched_start, schedule_end=sched_end,
                      schedule_minutes=self._int_from(self.sched_min, 1, 60, self.s["schedule_minutes"]),
                      black_all_screens=self.all_var.get(), update_check=self.update_on.get(),
                      watch_wallpaper=self.watch_var.get(),
                      display_model=self.display_model_var.get().strip()[:60],
                      display_models=self.typed_models(),
                      display_model_target=self._target_key(), black_screen=self.black_screen_var.get())
        if not self.s["watch_wallpaper"]:
            self._wp_now = None  # fall back to Wallpaper Engine's settings file
        save_settings(self.s)
        self.apply_theme()
        self.refresh_startup_note()
        self.flash_saved()
        self.apply_taskbar_clear()
        try:
            set_startup(self.s["startup"])
        except OSError as e:
            self.set_status(f"Couldn't change startup setting: {e}")
        if not self.enabled.get() and self.is_black:
            self.end_black()

    def browse(self):
        folder = filedialog.askdirectory(title="Select the wallpaper_engine folder")
        if folder:
            self.path_var.set(folder)
            self.on_change()
            self.resolve_we()

    def _driver_label(self, key):
        try:
            return DRIVER_LABELS[DRIVER_KEYS.index(str(key))]
        except ValueError:
            return DRIVER_LABELS[0]

    def on_driver_change(self):
        """The drop-down chose a driver: keep the setting, save it, and say what is now driving."""
        label = self.driver_var.get()
        try:
            self.s["wallpaper_driver"] = DRIVER_KEYS[DRIVER_LABELS.index(label)]
        except ValueError:
            self.s["wallpaper_driver"] = "auto"
        self.on_change()
        self.refresh_driver_note()

    def refresh_driver_note(self):
        """One plain line saying which program is driving the black screen right now, and what that means."""
        if not hasattr(self, "driver_note"):
            return
        if self.active_driver() == "windows":
            self.set_text(self.driver_note, "Driving Windows' own wallpaper: it blacks every screen at once and "
                                            "puts your wallpaper back when you return. No Wallpaper Engine needed.")
        elif self.we_dir:
            self.set_text(self.driver_note, f"Driving Wallpaper Engine ({self.we_dir}).")
        else:
            self.set_text(self.driver_note, "Wallpaper Engine not found - Windows' own wallpaper will drive the "
                                            "black screen instead.")

    def refresh_we_get_button(self):
        """The 'Get Wallpaper Engine' offer exists exactly while the app cannot find one: once it is found the
        card's own words say so, and an offer to install it would be noise."""
        if not hasattr(self, "we_get_btn"):
            return
        show = not self.we_dir
        if show != getattr(self, "_we_get_shown", None):
            self._we_get_shown = show
            if show:
                self.we_get_btn.pack(anchor="w", pady=(self.pixels(4), 0))
            else:
                self.we_get_btn.pack_forget()

    def get_wallpaper_engine(self):
        """Open the one click that installs Wallpaper Engine: its Steam page when Steam is on this PC, the
        maker's site when it is not. A paid Steam app cannot be installed by a script, so the script-equivalent
        here is the page where a person's one click does it."""
        page = we_store_page()
        try:
            if page.startswith("steam://"):
                os.startfile(page)  # the shell knows the steam protocol; a browser tab would not
            else:
                webbrowser.open(page)
        except Exception:
            log_error("opening the Wallpaper Engine page")
        self.set_status("Wallpaper Engine is a paid Steam app - I opened the page where one click installs it. "
                        "Run it as the same user as this app, then it will be found automatically.")

    def resolve_we(self):
        self.we_dir = find_we_dir(self.path_var.get().strip())
        if self.we_dir and not self.path_var.get().strip():
            self.path_var.set(str(self.we_dir))  # show what was found, not an empty box
        if self.we_dir:
            try:
                ensure_black_project(self.we_dir)
            except OSError as e:
                self.set_status(f"Can't write black wallpaper: {e}")
                self.we_dir = None
        self._wp_cache = None
        if self._wp_loaded:
            self._refill_wallpapers()
        if hasattr(self, "black_combo"):
            self.refresh_black_options()
        self.refresh_we_get_button()
        self.refresh_driver_note()

    def restore(self):
        if NATIVE_STATE_FILE.exists():  # a black screen driven through Windows' own wallpaper
            self.restore_native()
            return
        if not (STATE_FILE.exists() and self.we_dir):
            return
        try:
            items = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(items, dict):  # left over from a newer test build
                items = [[items.get("monitor"), items["file"]]]
            exe = we_exe(self.we_dir)
            connected = len(list_monitors()) or 99
            # numbered screens that aren't plugged in are skipped; screens named by a location id are always tried
            items = [i for i in items if not (isinstance(i[0], int) and i[0] >= connected)]
            # other screens first, the main screen (no id) last, so a wallpaper you picked always ends up on top
            for selector, file in sorted(items, key=lambda i: i[0] is None):
                open_wallpaper(exe, file, selector)
            log(f"restored {items}")
        except (OSError, subprocess.SubprocessError):
            log_error("restoring the wallpaper (Wallpaper Engine didn't answer - will retry at next start)")
            return  # keep the saved state so a later attempt can still put the wallpaper back
        except (ValueError, KeyError, IndexError, TypeError):
            log_error("reading the saved wallpaper (the file was damaged and has been discarded)")
        STATE_FILE.unlink(missing_ok=True)

    def _tab_names(self):
        """The pages in the row right now, as the notebook names them."""
        return [str(tab) for tab in self.tabs.tabs()]

    def show_details(self):
        """Open the report page. It is not one of the five tabs you browse - it is where a problem sends you - so it
        joins the row while you are reading it and leaves again when you pick a tab. No pop-up window."""
        if str(self.details_tab) not in self._tab_names():
            self.tabs.add(self._details_page[0], text="Details")
        self.tabs.select(self.details_tab)
        self.refresh_details()

    def hide_details(self):
        """Take the report out of the row again. Its widgets are only hidden, so the next look is instant."""
        if str(self.details_tab) in self._tab_names():
            self.tabs.forget(self.details_tab)

    def on_tab_changed(self, _event=None):
        selected = self.tabs.select()
        if selected != str(self.details_tab):
            self.hide_details()  # any real tab: the report has finished its job
        if selected == str(self.screensaver_tab):
            self.refresh_screensaver_note()  # Windows may have put its own screensaver back since the window opened
            if not self._wp_loaded:  # the wallpaper pick list sits on this page, and filling it costs a call
                self._wp_loaded = True
                self._refill_wallpapers()
        elif selected == str(self.details_tab):
            self.refresh_details()
        elif selected == str(self.stats_tab):
            self.update_stats_view(force=True)
        elif selected == str(self.display_tab):
            if self._displays_loaded:
                self.render_display_report()  # what is switched on in the app may have changed
                self.refresh_screen_status()  # the lit-hours line and the mode card, for the screen chosen now
                self.refresh_mode_note()
            else:
                self.refresh_display_info()  # this ends by refreshing both of those itself
        self.need_wraps()  # a page shown for the first time now has real widths to wrap its text into

    def refresh_details(self):
        try:
            mons = ", ".join(monitor_label(m, display_number(m, i + 1), self.display_name_for(m))
                             for i, m in enumerate(list_monitors()))
            lines = [f"{APP_NAME} {APP_VERSION} - made by {APP_AUTHOR}", "", "Health check:"] + list(self._health) + [
                "", f"Displays: {mons}", f"Panels: {panel_summary(self._displays, self.s)}",
                ("Wallpaper driver: Windows' own wallpaper" if self.active_driver() == "windows"
                 else f"Wallpaper Engine folder: {self.we_dir}"),
                f"Windows build: {windows_build()}",
                "Windows events this session: " + (", ".join(f"{name} {count}" for name, count
                                                              in sorted(self._events_seen.items()))
                                                   or "none yet") + ("" if self._watching_events
                                                                     else " (watching unavailable)"),
                f"Keyboard and mouse go to the desktop: {session_desktop() or '(not your session)'}",
                f"Taskbar effect: {'clear' if self._clear_applied else 'fade' if self._fade_applied else 'off'} "
                f"(last check: {self._clear_result})"]
            if taskbar_is_xaml():
                ttb = find_translucenttb()
                state = ("running" if ttb["running"] else "installed, not running" if ttb["installed"]
                         else "not installed")
                lines.append(f"Taskbar is XAML-drawn (Windows 11): full see-through is TranslucentTB's job "
                             f"({state})")
            lines += ["Taskbar windows:"] + describe_taskbar() + [""]
            if self.active_driver() == "windows":
                saved = NATIVE_STATE_FILE.read_text(encoding="utf-8") if NATIVE_STATE_FILE.exists() \
                    else "(none - not black)"
                lines += [f"Current Windows wallpaper: {native_wallpaper_path() or '(none showing)'}",
                          "Saved to restore when the black screen ends: " + saved]
            else:
                header = len(lines)
                for e in (read_entries(self.we_dir) if self.we_dir else []):
                    lines += [f"[{e['key'] or 'single'}] {e['title']}", f"  file: {e['file']}",
                              f"  config: {json.dumps(e['raw'])[:500]}", ""]
                if len(lines) <= header:
                    lines.append("No selected wallpapers found in config.json")
                choice = self.s["restore_choice"]
                saved_line = (f"{choice['title']}  ({choice['file']})"
                              if self.s["restore_mode"] == "fixed" and choice else "Automatic")
                lines += ["Saved in this app as the wallpaper to go back to: " + saved_line,
                          "Wallpaper Engine reports it is showing (main screen): "
                          + str(self._wp_now or "(no answer - reading Wallpaper Engine's config.json instead)"),
                          f"Times Wallpaper Engine was asked: {self._wp_queries} (last at {self._wp_last_query})",
                          "", "Will restore:",
                          json.dumps(self.apply_restore_choice(self.wallpaper_before(LOOKBACK_SECONDS)))]
            tail = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-12:] if LOG_FILE.exists() else []
            lines += ["", "Recent log (newest last):"] + (tail or ["(nothing logged yet)"])
        except Exception as ex:
            log_error("building the details")
            lines = [f"Error: {ex}"]
        self.details_text.delete("1.0", "end")
        self.details_text.insert("1.0", "\n".join(lines))

    def copy_details(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.details_text.get("1.0", "end"))

    def start_wallpaper_watcher(self):
        threading.Thread(target=self._watch_wallpaper, daemon=True).start()

    def _watch_once(self, state):
        """Ask Wallpaper Engine what it is showing - but only when needed. Starting its command-line program is the
        one thing here that can disturb the screen, so it happens only when its settings file changed or every two
        minutes, never while a game, video or call is active, and never if you switched it off on the first tab.
        Returns True if it asked."""
        if not (self.s["watch_wallpaper"] and self.we_dir and self.active_driver() == "engine") \
                or self.is_black or self._busy:
            return False
        try:
            mtime = (self.we_dir / "config.json").stat().st_mtime
        except OSError:
            mtime = None
        now = time.monotonic()
        if mtime == state.get("mtime") and now - state.get("asked", -1e9) < 120:
            return False
        state["mtime"], state["asked"] = mtime, now
        exe = we_exe(self.we_dir)
        path = get_current_wallpaper(exe) if exe else None
        self._wp_queries += 1
        self._wp_last_query = time.strftime("%H:%M:%S")
        if path:
            self._wp_now = path
        return True

    def _watch_wallpaper(self):
        """Background thread (never touches the window)."""
        state = {}
        while True:
            try:
                self._watch_once(state)
            except Exception:
                state["errors"] = state.get("errors", 0) + 1
                if state["errors"] <= 3:  # don't flood the log if it keeps failing
                    log_error("watching the wallpaper")
            if self._stop.wait(3):
                break

    def sample_wallpaper(self):
        """Remember what Wallpaper Engine is showing on the main screen (recorded only when it changes)."""
        if self.active_driver() == "windows":
            self._sample_native()
            return
        if not self.we_dir:
            return
        main = None
        if self._wp_now:  # the watcher asked Wallpaper Engine itself
            main = [[None, normalize_wallpaper_path(self._wp_now)]]
        else:  # no answer from Wallpaper Engine yet - fall back to its config file
            try:
                mtime = (self.we_dir / "config.json").stat().st_mtime
                if mtime == self._cfg_mtime:
                    return  # config unchanged, so the wallpaper is too
                current = current_wallpapers(self.we_dir)
            except Exception:
                return  # file busy or mid-write - try again next time
            self._cfg_mtime = mtime
            if current:
                main = [[None, current[0][1]]]
        if not main or BLACK_NAME in str(main[0][1]):
            return  # nothing found, or it is our own black wallpaper
        if not self.history or self.history[-1][1] != main:
            self.history.append((time.monotonic(), main))
            del self.history[:-50]
            self._remembered_title = wallpaper_title(self.we_dir, main[0][1])
            self.refresh_name()

    def _sample_native(self):
        """Keep the 'remembered wallpaper' line honest while driving Windows' own wallpaper: show the picture on
        the desktop now, as long as it is not our own black screen."""
        path = native_wallpaper_path()
        if not path:
            return
        if Path(path).name.lower() in (NATIVE_BLACK_NAME.lower(), NATIVE_BLACK_NAME.lower()[:-4] + ".bmp"):
            return  # our own black picture - not a wallpaper worth remembering
        title = Path(path).stem
        if title != self._remembered_title:
            self._remembered_title = title
            self.refresh_name()

    def wallpaper_before(self, seconds):
        """The wallpaper that was showing `seconds` ago (or the earliest one known)."""
        cutoff = time.monotonic() - seconds
        chosen = None
        for seen_at, wallpapers in self.history:
            if seen_at > cutoff:
                break
            chosen = wallpapers
        if chosen is None and self.history:
            chosen = self.history[0][1]
        return chosen

    def collect_screens(self, exe, only_index=None):
        """Screens Wallpaper Engine knows about and what each shows right now: [[selector, path], ...].
        With only_index, just the screen carrying that Wallpaper Engine number."""
        found = []
        try:
            for screen in screen_selectors(self.we_dir):
                if only_index is not None and we_screen_index(screen) != only_index:
                    continue
                path = get_current_wallpaper(exe, selector=screen["selector"]) or screen["file"]
                path = normalize_wallpaper_path(path)
                if BLACK_NAME not in path:
                    found.append([screen["selector"], path])
        except Exception:
            log_error("reading the screens")
            return None
        return found or None

    def black_selector(self):
        """The Wallpaper Engine number of the screen that goes black (and gets a clicked wallpaper); None when every
        screen is to be done at once."""
        if self.s["black_all_screens"]:
            return None
        return screen_choice(self.s["black_screen"])

    def active_driver(self):
        """Which wallpaper program actually drives the black screen right now: 'engine' or 'windows'. 'auto'
        means Wallpaper Engine when it is found, and Windows' own wallpaper when it is not."""
        mode = str(self.s.get("wallpaper_driver", "auto"))
        if mode == "windows":
            return "windows"
        if mode == "engine":
            return "engine"
        return "engine" if self.we_dir else "windows"

    def go_black_native(self):
        """Black the screens through Windows' own wallpaper: remember the picture that is showing, set black,
        put the windows away. No Wallpaper Engine, and no COM - SystemParametersInfo only. Every screen goes
        black at once; per-screen blacking is what a wallpaper app is for."""
        current = native_wallpaper_path()
        if not current:
            return False  # nothing showing to put back - the same honesty as the Wallpaper Engine path
        black = native_black_image()
        if not black:
            return False
        try:
            NATIVE_STATE_FILE.write_text(json.dumps([[None, current]]), encoding="utf-8")
        except OSError:
            return False
        if not set_native_wallpaper(black):
            NATIVE_STATE_FILE.unlink(missing_ok=True)
            return False
        log(f"going black (Windows wallpaper); will restore {current}")
        self.minimised = minimise_windows(self.s["display"])
        self.hide_extras()
        return True

    def restore_native(self):
        """Put the wallpaper that was showing before the black screen back, the way Windows had it."""
        try:
            items = json.loads(NATIVE_STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log_error("reading the saved Windows wallpaper")
            return  # keep the file so a later attempt can still put the wallpaper back
        restored = True
        for item in items if isinstance(items, list) else []:
            try:
                _selector, path = item
            except (TypeError, ValueError):
                continue
            if path and not set_native_wallpaper(path):
                restored = False
        if restored:
            NATIVE_STATE_FILE.unlink(missing_ok=True)
        else:
            log_error("putting the Windows wallpaper back - will retry at next start")

    def go_black(self):
        if self.active_driver() == "windows":
            return self.go_black_native()
        self.sample_wallpaper()
        exe = we_exe(self.we_dir)
        if not exe:
            return False
        saved = self.wallpaper_before(LOOKBACK_SECONDS)
        every = self.s["black_all_screens"]
        chosen = None if every else screen_choice(self.s["black_screen"])
        screens = self.collect_screens(exe, None if every else chosen)
        if screens:
            saved, targets = screens, [w[0] for w in screens]
        elif every or chosen in (None, 0):
            targets = [None]  # None = Wallpaper Engine's main (first) screen
        else:  # Wallpaper Engine did not list that screen; still send it to the screen you chose instead of
            targets = [chosen]  # quietly blacking the first screen, which is the one you did not ask for
            log(f"Wallpaper Engine did not list screen {chosen + 1} - sending the black screen to it anyway")
        if not saved:  # nothing recorded yet - ask Wallpaper Engine right now
            now = get_current_wallpaper(exe, selector=targets[0])
            if now:
                saved = [[targets[0], normalize_wallpaper_path(now)]]
            else:
                try:
                    current = [w for w in current_wallpapers(self.we_dir) if BLACK_NAME not in str(w[1])]
                except Exception:
                    current = []
                saved = [[targets[0], current[0][1]]] if current else None
        if saved and len(saved) == len(targets):  # every restored wallpaper goes back to its own screen
            saved = [[targets[i], saved[i][1]] for i in range(len(saved))]
        saved = self.apply_restore_choice(saved)
        if not saved:
            return False
        STATE_FILE.write_text(json.dumps(saved), encoding="utf-8")
        black = self.we_dir / "projects/myprojects" / BLACK_NAME / "project.json"
        log(f"going black on {list(dict.fromkeys(targets))}; will restore {saved}")
        for target in dict.fromkeys(targets):  # each screen once; with no id only the main screen is changed
            open_wallpaper(exe, black, target)
        self.minimised = minimise_windows(self.s["display"])
        self.hide_extras()
        return True

    def end_black(self):
        self.cancel_fade()
        self.restore()
        self.show_extras()
        if self.s["restore_windows"]:
            restore_windows(self.minimised)
        self.minimised = []
        self.is_black = False
        self.test_end = 0.0
        self.test_btn.config(text="Test now")

    def test_now(self):
        """Go black for TEST_SECONDS, then revert by itself. Pressing it again ('Revert now') reverts immediately."""
        if self.is_black:
            if self.test_end:          # a test is running - revert right away
                self.end_black()
            return
        if self.active_driver() == "engine" and not self.we_dir:
            self.set_status("Wallpaper Engine not found - use Browse.")
            return
        try:
            self.sample_wallpaper()
            if self.go_black():
                self.is_black = True
                self.test_end = time.monotonic() + TEST_SECONDS
                self.test_btn.config(text="Revert now")
            elif self.active_driver() == "windows":
                self.set_status("Couldn't black the screens through Windows' wallpaper - see Details.")
            else:
                self.set_status("Couldn't read current wallpaper from config.json - see Details.")
        except Exception as e:
            self.set_status(f"Error: {e}")

    # ----- screen time recorder -----
    def record_time(self, now):
        """Add the time since the last tick to 'on' or 'black'."""
        dt = now - self._last_stat_t
        self._last_stat_t = now
        state = "black" if self.is_black else "on"
        if state != self._cur_state:
            self._cur_state = state
            self._state_start = now
        if 0 < dt <= 10:  # ignore big gaps (the PC was asleep or the app was frozen)
            day = self.stats["days"].setdefault(time.strftime("%Y-%m-%d"), {"on": 0.0, "black": 0.0})
            day[state] += dt
            self._sess[state] += dt
            if state == "on":  # lit time is burn-in time: count it against each screen's pixel-clean reminder
                rest = self.stats.setdefault("rest", {})
                for info in self._displays:
                    signature = display_signature(info)
                    rest[signature] = rest.get(signature, 0.0) + dt / 3600.0
                self.remind_pixel_clean()  # and say so in the tray when a screen passes its guide
        if now - self._last_stat_save >= 60:
            self._last_stat_save = now
            self.save_stats()
            if self.tabs.select() == str(self.display_tab):
                self.refresh_screen_status()  # the lit-hours line should keep up while it is being looked at
        self.update_stats_view(now)

    def update_stats_view(self, now=None, force=False):
        if not force and self.tabs.select() != str(self.stats_tab):
            return  # nobody is looking at the Stats tab, so don't redraw it every second
        now = time.monotonic() if now is None else now
        since = format_duration(now - self._state_start)
        self.set_text(self.stats_now, f"Screen has been {'black' if self._cur_state == 'black' else 'on'} for {since}")
        days = self.stats["days"]
        zero = {"on": 0.0, "black": 0.0}
        today = days.get(time.strftime("%Y-%m-%d"), zero)
        week_on = week_black = 0.0
        for i in range(7):
            d = days.get(time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400)), zero)
            week_on += d["on"]
            week_black += d["black"]
        all_on = sum(d["on"] for d in days.values())
        all_black = sum(d["black"] for d in days.values())

        def row(label, on, black):
            share = f"{black / (on + black) * 100:.0f}%" if on + black else "-"
            return f"{label:<13}{format_duration(on):>9}{format_duration(black):>10}{share:>7}"

        lines = [f"{'':<13}{'On':>9}{'Black':>10}{'Black%':>7}",
                 row("This session", self._sess["on"], self._sess["black"]),
                 row("Today", today["on"], today["black"]),
                 row("Last 7 days", week_on, week_black),
                 row("All recorded", all_on, all_black), ""]
        for i in range(7):  # newest first
            ts = time.time() - i * 86400
            d = days.get(time.strftime("%Y-%m-%d", time.localtime(ts)))
            if d:
                lines.append(row(time.strftime("%a %d %b", time.localtime(ts)), d["on"], d["black"]))
        self.set_text(self.stats_view, "\n".join(lines))
        self.set_text(self.care_view, "\n".join(self.care_lines()))

    def care_lines(self):
        """One line per screen for the Stats tab's care log: which screen it is, what kind of panel, how old the
        purchase date says it is, and how long this app has seen it lit."""
        if not self._displays:
            return ["Windows hasn't told this app about any screen yet."]
        notes = clean_screen_notes(self.s.get("screen_notes"))
        rest = self.stats.get("rest", {})
        kind_words_for = {"woled": "WOLED", "qd-oled": "QD-OLED", "oled": "OLED", "lcd": "LCD"}
        lines = []
        for info in self._displays:
            kind = panel_verdict(info, self.typed_model_for(info) or info.get("name", ""),
                                 panel_mode(self.s, info))["kind"]
            months = panel_age_months(notes.get(display_signature(info), {}).get("bought", ""))
            age = "date unknown" if months is None else age_words(months) + " old"
            hours = rest.get(display_signature(info), 0.0)
            # short lines on purpose: the care log is a mono table like the screen-time one, and at Text size 140%
            # a long line wraps under itself instead of sitting beside its own column
            lines.append(f"Display {info.get('number', '?')} - {display_title(info)} "
                         f"({kind_words_for.get(kind, kind or 'unknown')})")
            lines.append(f"  {age} - lit {hours:.0f} h")
            if hours >= REST_REMINDER_HOURS:
                lines.append("  the pixel-clean reminder is due")
        return lines

    def save_stats(self):
        days = self.stats["days"]
        for old in sorted(days)[:-90]:  # keep about three months
            days.pop(old, None)
        rest = self.stats.setdefault("rest", {})
        reminded = self.stats.setdefault("reminded", {})
        try:
            STATS_FILE.write_text(json.dumps({"days": {k: {"on": round(v["on"]), "black": round(v["black"])}
                                                       for k, v in days.items()},
                                              "rest": {k: round(v, 2) for k, v in rest.items()},
                                              "reminded": {k: round(float(v)) for k, v in reminded.items()}}),
                                  encoding="utf-8")
        except OSError:
            pass

    def reset_stats(self):
        if messagebox.askyesno("Reset statistics", "Delete all recorded screen time?"):
            self.stats = {"days": {}, "rest": {}, "reminded": {}}
            self._sess = {"on": 0.0, "black": 0.0}
            self.save_stats()
            self.update_stats_view()
            self.refresh_screen_status()

    # ----- choosing which wallpaper to go back to -----
    def set_text(self, widget, text):
        """Change a label's or button's text only when it really changed. Rewriting identical text every second
        makes Tk redraw the widget again and again, which can show up as flicker."""
        key = str(widget)
        if self._text_cache.get(key) != text:
            self._text_cache[key] = text
            widget.config(text=text)

    def refresh_name(self):
        choice = self.s["restore_choice"]
        if self.s["restore_mode"] == "fixed" and choice:
            self.name_var.set("Goes back to: " + choice["title"])
        else:
            self.name_var.set("Remembered wallpaper (main screen): " + self._remembered_title)

    def list_wallpapers(self, refresh=False):
        """[(title, project.json path), ...] for your own, default and Workshop wallpapers."""
        if self._wp_cache is not None and not refresh:
            return self._wp_cache
        found = []
        if self.we_dir:
            roots = [self.we_dir / "projects" / "myprojects", self.we_dir / "projects" / "defaultprojects",
                     self.we_dir.parent.parent / "workshop" / "content" / "431960"]
            for root in roots:
                try:
                    for project in root.glob("*/project.json"):
                        if project.parent.name == BLACK_NAME:
                            continue
                        try:
                            title = json.loads(project.read_text(encoding="utf-8-sig")).get("title")
                        except (OSError, ValueError):
                            continue
                        found.append((str(title or project.parent.name), project))
                except OSError:
                    continue
        found.sort(key=lambda w: w[0].lower())
        self._wp_cache = found
        return found

    def choose_wallpaper(self, path):
        """Show the picked wallpaper now. If the screen is black at the moment, use it when the black ends."""
        if self.active_driver() == "windows":  # no Wallpaper Engine: Windows' own wallpaper does the showing
            if self.is_black:
                try:
                    NATIVE_STATE_FILE.write_text(json.dumps([[None, str(path)]]), encoding="utf-8")
                except OSError:
                    pass
                return "  (it will appear when the black screen ends)"
            if set_native_wallpaper(path):
                self._remembered_title = Path(path).stem
                self.refresh_name()
                return "  - applied"
            return "  (Windows would not set that picture)"
        if self.is_black:
            try:
                STATE_FILE.write_text(json.dumps([[None, str(path)]]), encoding="utf-8")
            except OSError:
                pass
            return "  (it will appear when the black screen ends)"
        exe = we_exe(self.we_dir) if self.we_dir else None
        if not exe:
            return "  (Wallpaper Engine not found)"
        try:
            open_wallpaper(exe, path, self.black_selector())  # the screen you chose; none = the main screen
        except Exception as e:
            return f"  (couldn't apply it: {e})"
        if self.black_selector() is None:
            self._wp_now = str(path)
        return "  - applied"

    def apply_restore_choice(self, saved):
        """If you picked a specific wallpaper to return to, that is what the screen goes back to."""
        choice = self.s["restore_choice"]
        if self.s["restore_mode"] != "fixed" or not choice or not Path(choice["file"]).exists():
            return saved
        if self.s["black_all_screens"]:  # the other screens keep their own wallpapers; the main screen (no id) last
            others = [list(w) for w in (saved or []) if w[0] is not None]
            return others + [[None, choice["file"]]]
        if self.s["black_screen"] and saved:  # one chosen screen: it gets the wallpaper you picked
            return [[w[0], choice["file"]] for w in saved]
        return [[None if self.s["black_all_screens"] else screen_choice(self.s["black_screen"]), choice["file"]]]

    def build_restore_picker(self, win):
        """The wallpaper chooser, built into the given tab."""
        box = self.row(win)
        box.pack(fill="both", expand=True)
        self.wp_help = self.label(box, "Click a wallpaper to apply it now. It also becomes the one your screen "
                                       "goes back to after the black screen.", muted=True)
        self.wp_help.pack(anchor="w")
        current = tk.StringVar()
        self.wp_current_label = self.label(box, "", role="good")
        self.wp_current_label.configure(textvariable=current)
        self.wp_current_label.pack(anchor="w", pady=(4, 0))
        search = tk.StringVar()
        search_entry = self.entry_for(box, search)
        search_entry.pack(fill="x", pady=(6, 0))
        search_entry.bind("<Return>", lambda e: use_selected())
        self.tip(search_entry, "Type to narrow the list, press Enter to apply the first match.")
        holder = self.row(box)
        holder.pack(fill="both", expand=True, pady=6)
        listbox = tk.Listbox(holder, width=24, height=5, highlightthickness=1, relief="flat", exportselection=False)
        self.wp_listbox = listbox
        scrollbar = ttk.Scrollbar(holder, orient="vertical", command=listbox.yview)
        listbox.configure(yscrollcommand=scrollbar.set)
        listbox.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        shown = []
        pending = []  # the delayed 'apply' job, so scrolling with the arrow keys doesn't apply every step

        def show_current(note=""):
            choice = self.s["restore_choice"]
            fixed = self.s["restore_mode"] == "fixed" and choice
            current.set("Currently: " + (choice["title"] if fixed else "Automatic (the wallpaper that was on screen)")
                        + note)

        def refill(*_):
            query = search.get().strip().lower()
            shown[:] = [w for w in self.list_wallpapers() if query in w[0].lower()]
            listbox.delete(0, "end")
            for title, _path in shown:
                listbox.insert("end", title)

        def use_selected():
            pending.clear()
            try:
                picked = listbox.curselection()
            except tk.TclError:
                return  # the window was closed meanwhile
            if not picked or picked[0] >= len(shown):
                return
            title, path = shown[picked[0]]
            self.s["restore_mode"] = "fixed"
            self.s["restore_choice"] = {"title": title, "file": str(path)}
            save_settings(self.s)
            note = self.choose_wallpaper(path)
            show_current(note)
            self.refresh_name()
            if note.endswith("applied"):
                win.after(3000, lambda: verify(title, path))  # give Wallpaper Engine a moment to save its config

        def verify(title, path):
            """Ask Wallpaper Engine itself whether it really switched to this wallpaper."""
            choice = self.s["restore_choice"]
            if not choice or choice["file"] != str(path):
                return  # you've clicked something else since
            try:
                exe = we_exe(self.we_dir)
                now = get_current_wallpaper(exe) if exe else None
                if now is None:
                    show_current("  - applied (Wallpaper Engine didn't answer the check)")
                elif Path(now).parent.name == Path(str(path)).parent.name:
                    show_current("  - applied and confirmed by Wallpaper Engine")
                else:
                    show_current("  - sent to Wallpaper Engine, but it reports "
                                 f"'{wallpaper_title(self.we_dir, now)}' on the main screen")
            except Exception:
                pass

        def on_select(_event=None):
            if pending:
                win.after_cancel(pending.pop())
            pending.append(win.after(500, use_selected))

        listbox.bind("<<ListboxSelect>>", on_select)

        def use_auto():
            self.s["restore_mode"] = "auto"
            save_settings(self.s)
            show_current()
            self.refresh_name()

        search.trace_add("write", refill)
        # two buttons side by side are wider than a half-width card, so the one you press least goes underneath
        row = self.row(box)
        row.pack(fill="x", pady=(6, 0))
        self.button(row, "Go back to whatever was on", use_auto).pack(side="left")
        self.button(box, "Refresh list", lambda: (self.list_wallpapers(refresh=True), refill())).pack(
            anchor="w", pady=(self.pixels(4), 0))
        show_current()
        self._refill_wallpapers = refill  # filled the first time the first tab is shown

    # ----- schedule, fade, settings file, updates, health check, log -----
    def _int_from(self, var, low, high, fallback):
        try:
            return max(low, min(high, int(var.get())))
        except (ValueError, tk.TclError):
            return fallback

    def _time_from(self, var, fallback):
        text = var.get().strip()
        if parse_hhmm(text) is None:  # not a valid time - put the old one back
            var.set(fallback)
            return fallback
        return text

    def _sched_mode_key(self):
        return next((key for key, label in self.sched_modes if label == self.sched_mode_var.get()), "different")

    def schedule_info(self):
        """(allowed, timeout in seconds) after applying the schedule."""
        limit = int(self.slider.get()) * 60
        if not self.s["schedule_enabled"]:
            return True, limit
        now = time.localtime()
        inside = in_time_window(now.tm_hour * 60 + now.tm_min, parse_hhmm(self.s["schedule_start"]),
                                parse_hhmm(self.s["schedule_end"]))
        if self.s["schedule_mode"] == "only":
            return inside, limit
        return True, (int(self.s["schedule_minutes"]) * 60 if inside else limit)

    def start_fade(self):
        """Dim the main screen with a black overlay; when it is fully black the real black wallpaper is applied."""
        try:
            mons = list_monitors()
            mon = next((m for m in mons if m["primary"]), mons[0])
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.configure(bg="black")
            win.geometry(f"{mon['w']}x{mon['h']}+{mon['x']}+{mon['y']}")
            win.attributes("-topmost", True)
            win.attributes("-alpha", 0.0)
        except Exception:
            log_error("starting the fade")
            self.cancel_fade()
            return False
        self._fade_win = win
        self._fade_start = time.monotonic()
        self.root.after(50, self._fade_step)
        return True

    def _fade_step(self):
        win = self._fade_win
        if win is None:
            return
        try:
            seconds = self._int_from(self.fade_secs, 1, 10, self.s["fade_seconds"])
            progress = (time.monotonic() - self._fade_start) / seconds
            if progress > 0.05 and away_seconds() < WAKE_THRESHOLD:  # you touched something - stop dimming
                self.cancel_fade()
                return
            win.attributes("-alpha", min(1.0, progress))
            if progress < 1.0:
                self.root.after(50, self._fade_step)
                return
            if self.go_black():  # fully black: switch the real wallpaper, then drop the overlay once it has caught up
                self.is_black = True
                self.root.after(1500, self.cancel_fade)
            else:
                self.cancel_fade()
        except Exception:
            log_error("fading to black")
            self.cancel_fade()

    def cancel_fade(self):
        win, self._fade_win = self._fade_win, None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def export_settings(self):
        path = filedialog.asksaveasfilename(title="Export settings", defaultextension=".json",
                                            initialfile="oled-screensaver-settings.json",
                                            filetypes=[("JSON files", "*.json")])
        if not path:
            return
        data = {k: v for k, v in self.s.items() if k not in PORTABLE_SKIP}
        data["_app"] = f"{APP_NAME} {APP_VERSION}"
        try:
            Path(path).write_text(json.dumps(data, indent=2), encoding="utf-8")
            messagebox.showinfo(APP_NAME, f"Settings saved to:\n{path}")
        except OSError as e:
            messagebox.showerror(APP_NAME, f"Couldn't save the file:\n{e}")

    def import_settings(self):
        path = filedialog.askopenfilename(title="Import settings",
                                          filetypes=[("JSON files", "*.json"), ("All files", "*.*")])
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as e:
            messagebox.showerror(APP_NAME, f"That file couldn't be read as settings:\n{e}")
            return
        if isinstance(data, dict):
            data.pop("_app", None)
        clean, skipped = clean_settings(data)
        if not clean:
            messagebox.showwarning(APP_NAME, "That file doesn't contain any settings this app understands.")
            return
        self.s.update(clean)
        self.push_settings_to_ui()
        note = f" ({skipped} entries were ignored.)" if skipped else ""
        messagebox.showinfo(APP_NAME, f"Imported {len(clean)} settings.{note}")

    def reset_settings(self):
        if not messagebox.askyesno(APP_NAME, "Reset every setting to its default?\n"
                                             "(Your statistics and chosen wallpaper are kept.)"):
            return
        self.s.update({k: (list(v) if isinstance(v, list) else v) for k, v in DEFAULTS.items()
                       if k not in PORTABLE_SKIP})
        self.push_settings_to_ui()

    def push_settings_to_ui(self):
        """Show the values in self.s in every control, then save and apply them."""
        s = self.s
        self.enabled.set(s["enabled"])
        self.slider.set(s["minutes"])
        self.auto_pause.set(s["auto_pause"])
        self.call_var.set(s["call_pause"])
        self.media_var.set(s["media_pause"])
        self.fade_on.set(s["fade_enabled"])
        self.fade_secs.set(s["fade_seconds"])
        self.sched_on.set(s["schedule_enabled"])
        self.sched_mode_var.set(next((label for key, label in self.sched_modes if key == s["schedule_mode"]),
                                     self.sched_modes[0][1]))
        self.sched_start.set(s["schedule_start"])
        self.sched_end.set(s["schedule_end"])
        self.sched_min.set(s["schedule_minutes"])
        self.restore_win.set(s["restore_windows"])
        self.icons_var.set(s["hide_icons"])
        self.tbblack_var.set(s["taskbar_while_black"])
        self.all_var.set(s["black_all_screens"])
        self.sleep_on.set(s["sleep_enabled"])
        self.sleep_min.set(s["sleep_minutes"])
        self.startup.set(s["startup"])
        self.theme_var.set(self._theme_label(s["theme"]))
        self.scale_slider.set(s["ui_scale"])
        self.clear_var.set(s["taskbar_clear"])
        self.tint.set(s["taskbar_opacity"])
        self.fade_var.set(s["taskbar_fade"])
        self.fade_level.set(s["taskbar_fade_level"])
        self.update_on.set(s["update_check"])
        self.watch_var.set(s["watch_wallpaper"])
        # the 'its panel is' answer belongs to one screen, so refresh_display_choices() just below sets it
        self.black_screen_var.set(s["black_screen"])
        self.refresh_display_choices()
        self.on_change()  # saves, re-themes, applies the taskbar effects and the Start-with-Windows entry
        self.apply_scale()
        self.refit()
        self.refresh_name()

    # ----- updates: ask GitHub, say what is new, and hand the swap over to Windows -----
    def check_updates(self, manual=True):
        """Ask GitHub which version is newest, in a thread: the window must never wait on the internet."""
        if self._update_busy:
            return
        self._update_error = ""
        self._install_error = ""  # a fresh answer is a better story than last time's failed install
        self._update_busy = "Asking GitHub which version is newest..."
        self.refresh_update_card()
        threading.Thread(target=self._update_worker, args=(manual,), daemon=True).start()

    def _update_worker(self, manual):
        try:
            release = github_latest()
            newer = (parse_version(release["version"]) or ()) > (parse_version(APP_VERSION) or ())
            self._update_result = (release if newer else None, "", bool(manual))
        except Exception as exc:  # no internet, a proxy, GitHub rate-limiting - the log gets the detail
            log(f"asking GitHub about updates failed: {exc}")
            self._update_result = (None, f"{type(exc).__name__}: {exc}", bool(manual))

    def update_found(self, release, manual):
        """What to do with an answer from GitHub. A newer version is mentioned out loud once per version and only
        when the app looked on its own: pressing the button already gave the answer on the screen."""
        if not release:
            return
        version = release["version"]
        if self.s.get("update_skipped") == version:
            return  # you said you did not want this one, so it is not offered as anything
        self._release = release
        new_to_us = self.s.get("update_seen") != version
        self.s["update_seen"] = version
        save_settings(self.s)
        if new_to_us and not manual:
            if self.tray:
                self.notify_update(release)
            else:  # no tray icon to notify anybody, so the window is the only way of saying it
                self.show_whats_new()

    def notify_update(self, release):
        """A Windows notification, which is the only way to reach someone who is not looking at this window. The
        tray draws it on its own thread, so this hands over plain words and touches no widget."""
        if not self.tray:
            return
        try:
            self.tray.notify(f"Version {release['version']} is available",
                             f"{APP_NAME} - open the app and read What's new, or right-click this icon.")
        except Exception:
            log_error("the update notification")

    def remind_pixel_clean(self):
        """A tray notice when a screen passes its lit-hour guide, and then once a week after, so the pixel-clean
        cycle is not missed just because the window is closed - the care log had been keeping the reminder to
        itself. The spacing is remembered in the stats file: a restart does not re-notify, and 'Reset lit
        hours' starts the count over."""
        if not self.tray or not self._displays:
            return
        rest = self.stats.setdefault("rest", {})
        reminded = self.stats.setdefault("reminded", {})
        now = time.time()
        for info in self._displays:
            signature = display_signature(info)
            hours = rest.get(signature, 0.0)
            if hours < REST_REMINDER_HOURS or now - reminded.get(signature, 0.0) < REMINDER_SPACING_SECONDS:
                continue
            try:
                self.tray.notify(f"{display_title(info)} is due for a pixel-clean cycle",
                                 f"{APP_NAME} - lit for {hours:.0f} hours, past the {REST_REMINDER_HOURS}-hour "
                                 f"guide. Run the cycle your manual describes, then press Reset lit hours.")
            except Exception:
                log_error("the pixel-clean reminder")  # a notice the tray cannot show must not stop the count
            reminded[signature] = now

    def release_line(self, release):
        """The quieter line under the headline: when it came out, how big it is, which file, and whether the file
        can be believed."""
        file = release.get("file") or {}
        bits = []
        if release.get("date"):
            bits.append(f"released {release['date']}")
        if file.get("size"):
            bits.append(f"{file['size'] / 1048576:.1f} MB")
        if file.get("name"):
            bits.append(file["name"])
        if not file.get("sha256"):
            bits.append("GitHub publishes no checksum for that file, so this app will not install it")
        return ", ".join(bits)

    def install_block(self):
        """Why the install button cannot be used, or an empty string when it can. Every reason here is a real one:
        no newer version, nothing to download, nothing to check it against, or no folder this app may write."""
        if not self._release:
            return "There is nothing newer to install."
        file = self._release.get("file") or {}
        if not file.get("url"):
            return "That release has no zip of the program to download."
        if not file.get("sha256"):
            return ("GitHub publishes no checksum for that file, so this app will not install something it cannot "
                    "check.")
        _folder, why_not = update_target()
        return why_not

    def update_state(self):
        """The two lines the Updates card shows, from what the app knows - never from what it hoped."""
        if self._update_busy:
            return self._update_busy, ""
        pending = self.s.get("update_pending") or {}
        if pending:
            return (f"{APP_NAME} {pending.get('to')} was handed over to Windows to install.",
                    "This app closed to let the swap happen, so this window being open means either the new version "
                    "is running now or the swap did not take - the line under the health check says which.")
        if self._install_error:
            return ("The update did not finish, and nothing was changed.", self._install_error)
        if self._update_error:
            top, bottom = "Could not ask GitHub about updates.", self._update_error
        elif self._release:
            blocked = self.install_block()
            top = f"Version {self._release['version']} is available - you have {APP_VERSION}."
            bottom = self.release_line(self._release) + ((" " + blocked) if blocked else "")
        else:
            asked = int(self.s.get("update_last") or 0)
            top = f"You have the newest version, {APP_VERSION}."
            bottom = (f"Asked GitHub {format_duration(max(0, time.time() - asked))} ago." if asked
                      else "This copy has not asked GitHub yet.")
        if self._update_done:  # the last handover, believed or not - said until the person has seen it
            bottom = self._update_done + " " + bottom
        return top, bottom

    def refresh_update_card(self):
        """Say on the card what the app knows: the headline, the honest detail, and whether the buttons can be used."""
        top, bottom = self.update_state()
        self.set_text(self.update_note, top)
        self.set_text(self.update_detail, bottom)
        blocked = self.install_block()
        self.whats_new_btn.state(["!disabled"] if self._release else ["disabled"])
        self.install_btn.state(["!disabled"] if not blocked else ["disabled"])

    def start_update(self):
        """Download, check, unpack, then close and let the script move the files. Asking once, and saying plainly
        what is about to happen, is the least an app can do before replacing itself."""
        blocked = self.install_block()
        if blocked:
            self.set_text(self.update_detail, blocked)
            return
        release, file = self._release, self._release["file"]
        folder = update_target()[0]
        if not messagebox.askyesno(
                APP_NAME,
                f"Install {APP_NAME} {release['version']} into\n\n  {folder}\n\n"
                "What happens next: the zip is downloaded and its SHA-256 checked against the one GitHub publishes "
                "for that file, then unpacked beside the program. Then this app closes and a small script waits for "
                "it to close, moves the old folder aside, puts the new one in its place, starts the app again and "
                "deletes the old folder and itself.\n\n"
                f"The download is {file['size'] / 1048576:.1f} MB. Your settings are kept - they live in %APPDATA%, "
                "not in the program folder.\n\nContinue?"):
            return
        self._update_busy = "Downloading..."
        self.refresh_update_card()
        threading.Thread(target=self._install_worker, args=(release,), daemon=True).start()

    def _install_worker(self, release):
        """Everything that can fail is done before the app closes, so a failure costs nothing more than the
        download. Only once the new files are sitting there checked and complete does the app hand over."""
        file = release["file"]
        folder = update_target()[0]
        parent = folder.parent
        staging, aside, bat = parent / "_update_new", parent / "_update_old", parent / "_update.bat"
        zip_path = parent / "_update_download.zip"
        exe = Path(sys.executable).name
        try:
            self._update_busy = "Downloading..."
            download_file(file["url"], zip_path, lambda text: setattr(self, "_update_busy", text))
            self._update_busy = "Checking the download's SHA-256..."
            if sha256_of(zip_path) != file["sha256"]:
                raise ValueError("the downloaded file's SHA-256 is not the one GitHub publishes for it")
            self._update_busy = "Unpacking it..."
            shutil.rmtree(staging, ignore_errors=True)
            program = unpack_zip(zip_path, staging)
            if not (program / exe).exists():
                raise ValueError(f"the zip does not contain {exe}, so it is not the program")
            if program != staging:  # the zip had one folder at the top: the swap wants that folder to be the program
                shutil.rmtree(parent / "_update_program", ignore_errors=True)  # anything left from a failed try
                shutil.move(str(program), str(parent / "_update_program"))
                shutil.rmtree(staging, ignore_errors=True)
                staging = parent / "_update_program"
            zip_path.unlink(missing_ok=True)
            self._update_busy = "Handing the swap to Windows..."
            bat.write_text(handover_script(bat, folder, staging, aside, exe, os.getpid(),
                                           parent / "update-log.txt"), encoding="utf-8", newline="\r\n")
            self.s["update_pending"] = {"from": APP_VERSION, "to": release["version"],
                                        "when": time.strftime("%Y-%m-%d %H:%M")}
            save_settings(self.s)  # the next start reads this and says whether the new version really arrived
            log(f"handing over to {bat} to update {APP_VERSION} -> {release['version']}")
            subprocess.Popen(["cmd", "/c", str(bat)], cwd=str(parent), close_fds=True,
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
            self.root.after(0, self.quit)  # the script is waiting for this process to be gone, and Tk may only
            return  # be closed by the main thread - so this thread asks for the close and stops touching anything
        except Exception as exc:
            shutil.rmtree(staging, ignore_errors=True)
            zip_path.unlink(missing_ok=True)
            log_error("installing the update")
            self._install_result = f"{type(exc).__name__}: {exc}"

    def finish_pending_update(self):
        """Believe an update only when the new version is the one actually running. The script cannot report to the
        app, because by then the app is not running yet - so the app judges it at the next start instead."""
        pending = self.s.get("update_pending")
        if not pending:
            return
        got, wanted = parse_version(APP_VERSION), parse_version(str(pending.get("to", "")))
        where = Path(sys.executable).resolve().parent if FROZEN else APP_DIR
        leftovers = [where.parent / name for name in ("_update_new", "_update_program", "_update_old",
                                                      "_update_download.zip", "_update.bat")]
        log_file = where.parent / "update-log.txt"
        if got and wanted and got >= wanted:
            self._update_done = f"Updated from {pending.get('from')} to {APP_VERSION}, and this is that version."
            log(self._update_done)
            for path in leftovers:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
            log_file.unlink(missing_ok=True)
            self.s["update_pending"] = None
            save_settings(self.s)
        else:
            self._update_done = (f"The update to {pending.get('to')} did not take: this is still {APP_VERSION}."
                                 + (f" {log_file} has what the script said." if log_file.exists()
                                    else " Nothing was left behind to explain it."))
            log_error(self._update_done)

    def show_whats_new(self):
        """The notes written for the newest release, in a window of their own. They come from GitHub, where they are
        written out of the changelog when a version is published, so this says the same thing CHANGELOG.md does."""
        release = self._release
        if not release:
            self.set_text(self.update_detail, "Nothing newer to describe - press Check now to ask GitHub again.")
            return
        t, version = self.theme, release["version"]
        win = tk.Toplevel(self.root)
        win.title(f"What's new in {APP_NAME} {version}")
        win.geometry("640x540")
        win.configure(bg=t["bg"])
        set_titlebar_dark(win, bool(t["dark"]))
        self.label(win, f"{APP_NAME} {version}", bold=True, size=13).pack(anchor="w", padx=18, pady=(16, 0))
        self.label(win, f"You have {APP_VERSION}. " + (self.release_line(release) or ""),
                   muted=True).pack(anchor="w", padx=18, pady=(2, 0))
        box = self.text_box(win, "TkTextFont")
        box.pack(fill="both", expand=True, padx=18, pady=(10, 6))
        box.insert("1.0", release_notes(release.get("notes")))
        box.configure(state="disabled")

        def skip():
            """Stop asking about this one version - a choice the person made, so it is kept and repeated."""
            self.s["update_skipped"] = version
            self.s["update_seen"] = version
            save_settings(self.s)
            self._release = None
            win.destroy()
            self.refresh_update_card()
            self.refresh_tray(force=True)
            self.toast(f"Not telling you about {version} again")

        row = tk.Frame(win, bg=t["bg"])
        row.pack(fill="x", padx=18, pady=(0, 14))
        self.button(row, "Skip this version", skip).pack(side="left")
        self.button(row, "Open the release page",
                    lambda: webbrowser.open(release.get("page") or RELEASES_URL)).pack(side="left", padx=8)
        self.button(row, "Not now", win.destroy).pack(side="right")
        if not self.install_block():
            self.button(row, "Download and install", lambda: (win.destroy(), self.start_update()),
                        primary=True).pack(side="right", padx=8)
        win.bind("<Escape>", lambda _event: win.destroy())
        win.lift()

    def run_health_check(self):
        if self._health_running:
            return
        self._health_running = True
        self._last_health = time.monotonic()
        self._health = ["Running health check..."]
        threading.Thread(target=self._health_worker, daemon=True).start()

    def _health_worker(self):
        try:
            lines = self.health_checks()
        except Exception:
            log_error("health check")
            lines = ["[FAIL] The health check itself crashed - see the log."]
        self._health = lines
        self._health_done = True

    def health_checks(self):
        """A list of '[OK] / [WARN] / [FAIL] ...' lines describing whether everything the app relies on works."""
        lines = []

        def add(state, text):
            lines.append(f"[{state}] {text}")

        if self.active_driver() == "windows":
            add("OK", "Driving Windows' own wallpaper - no Wallpaper Engine needed.")
            current = native_wallpaper_path()
            add("OK" if current else "WARN", f"Current wallpaper readable: {current}" if current else
                "Couldn't read a current wallpaper - a black screen would have nothing to go back to")
            black = native_black_image()
            add("OK" if black else "WARN", "Black wallpaper image is in place" if black else
                "Couldn't create the black wallpaper image - the settings folder may not be writable")
        else:
            we = self.we_dir
            add("OK" if we else "FAIL", f"Wallpaper Engine folder: {we}" if we else
                "Wallpaper Engine folder not found - set it in the App tab")
            exe = we_exe(we) if we else None
            add("OK" if exe else "FAIL", f"Program found: {exe.name}" if exe else
                "Wallpaper Engine program not found")
            running = bool(running_exe_names() & {"wallpaper32.exe", "wallpaper64.exe"})
            add("OK" if running else "FAIL", "Wallpaper Engine is running" if running else
                "Wallpaper Engine is not running - start it")
            if exe:
                current = get_current_wallpaper(exe)
                if current:
                    add("OK", f"Wallpaper Engine answers commands (main screen: {wallpaper_title(we, current)})")
                elif running:
                    add("WARN", "Wallpaper Engine is running but did not answer getWallpaper. On some builds that "
                                "answer is not handed to a program that asks at all - Wallpaper Engine's own notes "
                                "say so - so this app reads config.json instead, which can lag behind what is "
                                "showing")
                else:
                    add("WARN", "Wallpaper Engine didn't answer. If it runs as administrator, a normal app can't "
                                "control it")
            if we:
                try:
                    count = len(read_entries(we))
                    add("OK" if count else "WARN", f"config.json readable ({count} screen entries)")
                except Exception as e:
                    add("WARN", f"Couldn't read config.json: {e}")
                black = we / "projects" / "myprojects" / BLACK_NAME / "project.json"
                add("OK" if black.exists() else "WARN", "Black wallpaper is in place" if black.exists() else
                    "Black wallpaper is missing (it is created automatically when the folder is writable)")
        want, how = bool(self.s["startup"]), startup_how()
        if want == bool(how):
            add("OK", f"Start with Windows: {'on (' + how + ')' if how else 'off'}")
        else:
            add("WARN", f"Start with Windows: you asked for {'on' if want else 'off'} but it is "
                        f"{'on through the ' + how if how else 'off'}. Antivirus software often blocks this - "
                        "allow the program there, then untick and tick the box in the App tab")
        add("OK" if self.tray else "WARN", "Tray icon is active" if self.tray else
            "No tray icon (rebuild with build_exe.bat to include it)")
        add("OK" if self._watching_events else "WARN",
            "Watches Windows locking, sleeping and screen changes" if self._watching_events else
            "Can't listen for Windows events - sleep, unlock and unplugged screens are only noticed by the timer")
        seen = screensaver_verdict()
        add("WARN" if seen["warn"] else "OK", seen["text"])
        if self._displays:
            add("OK", "Panels: " + panel_summary(self._displays, self.s))
        else:
            add("WARN", "No monitor has reported its details to Windows, so this app can't tell what kind of panel "
                        "you have - press Detect again on the Screens tab, or type the model number there")
        try:
            probe = APP_DIR / ".write_test"
            probe.write_text("x")
            probe.unlink()
            add("OK", f"Settings folder is writable: {APP_DIR}")
        except OSError as e:
            add("FAIL", f"Can't write to the settings folder: {e}")
        add("OK" if ERROR_COUNT == 0 else "WARN", "No errors logged this session" if ERROR_COUNT == 0 else
            f"{ERROR_COUNT} error(s) logged this session - see the log below")
        if self._update_done:
            add("OK" if self._update_done.startswith("Updated") else "WARN", self._update_done)
        pending = self.s.get("update_pending") or {}
        if pending:  # a handover the app has not yet been able to believe
            add("WARN", f"The update to {pending.get('to')} has not been confirmed: this copy is still {APP_VERSION}. "
                        "Start the app from its usual folder and it will say whether the new version arrived")
        folder, blocked = update_target()
        if blocked:
            add("OK" if not FROZEN else "WARN", f"Updates: {blocked}")
        else:
            add("OK", f"Updates can be installed here: {folder}")
        return lines

    def poll_background(self):
        """Pick up results from background threads (health check, update check) and update the warning label."""
        if self._health_done:
            self._health_done = False
            self._health_running = False
            if self.tabs.select() == str(self.details_tab):
                self.refresh_details()
        if self._update_result:
            release, why_not, manual = self._update_result
            self._update_result = None
            self._update_busy = ""
            self.s["update_last"] = int(time.time())
            save_settings(self.s)  # 'once a day' has to survive closing the window, so the day is written down
            self._update_error = why_not
            self._release = None  # update_found is the one that decides whether it is worth showing
            if release:
                self.update_found(release, manual)
            self.refresh_update_card()  # whatever the answer was, the card has to say that now
        if self.s["update_check"] and not self._update_busy and \
                time.time() - float(self.s.get("update_last") or 0) > DAILY:
            self.check_updates(manual=False)  # 'once a day' means a day, not only at startup
        if self._install_result:
            self._update_busy = ""
            self._install_error = self._install_result  # not _update_error: this is not about asking GitHub
            self._install_result = None
            self.refresh_update_card()
        if self._ttb_install_result:
            ok, message = self._ttb_install_result
            self._ttb_install_result = None
            self._ttb_install_busy = False
            self._ttb_install_done(ok, message)
        if self._update_done and not self._update_toasted:  # a handover from the last start, judged by the app itself
            self._update_toasted = True
            self.toast(self._update_done.split(":")[0])
            self.refresh_update_card()
        if time.monotonic() - self._last_startup_check > 20:  # a registry read, so not every second
            self._last_startup_check = time.monotonic()
            self.refresh_startup_note()
        if not self._health_running and time.monotonic() - self._last_health >= 120:
            self.run_health_check()  # so a [FAIL] taken while Wallpaper Engine was still starting stops saying so
        self.refresh_tray()  # cheap: it does nothing unless the state, the theme or a tick has actually moved
        self.update_warning()

    def refresh_startup_note(self):
        """Say it under the box when Windows did not take the start-with-Windows setting."""
        text = startup_note() if self.s["startup"] and not startup_is_on() else ""
        self.set_text(self.startup_note, text)

    # ----- Windows' own screensaver, which can cover the black screen -----
    def refresh_screensaver_note(self):
        """The line by the button on the Screensaver tab: what Windows has set now, and what the button can do."""
        seen = screensaver_verdict()
        st, text = seen["state"], seen["text"]
        if not st["runs"] and self.s.get("screensaver_saved"):
            text = ("Windows' own screensaver is off because this app switched it off. The button here puts back "
                    "exactly what was set before, including the same screensaver.")
            label, usable = "Put Windows' screensaver back", True
        elif st["policy"]:
            label, usable = "An administrator's policy set it", False
        elif st["runs"]:
            label, usable = "Turn Windows' screensaver off", True
        else:
            label, usable = "Nothing to turn off", False
        self.set_text(self.screensaver_note, text)
        self.set_text(self.screensaver_btn, label)
        if getattr(self, "_screensaver_usable", None) != usable:
            self._screensaver_usable = usable
            self.screensaver_btn["state"] = tk.NORMAL if usable else tk.DISABLED

    def on_screensaver_fix(self):
        """Switch Windows' own screensaver off, or put back what was there before this app moved it. Either way the
        app then reports what Windows really has, not what it asked for."""
        st = windows_screensaver()
        if st["policy"] and st["runs"]:
            messagebox.showwarning(APP_NAME, "An administrator's policy chose this screensaver, so this app cannot "
                                             "change it.")
            return
        saved = self.s.get("screensaver_saved") or {}
        turning_off = st["runs"]
        if set_windows_screensaver("0" if turning_off else str(saved.get("active", "1"))) is None:
            self.set_status("Windows refused to change its own screensaver setting - antivirus software does that.")
            return
        if windows_screensaver()["runs"] == turning_off:  # written, but Windows says nothing changed
            self.set_status("Windows put its own screensaver straight back on - check your antivirus software.")
            self.refresh_screensaver_note()
            return
        if turning_off:  # remember exactly what Windows had, so the button can put that same one back
            self.s["screensaver_saved"] = {"active": st["active"] or "", "exe": st["exe"]}
        else:
            self.s["screensaver_saved"] = None
        save_settings(self.s)
        self.refresh_screensaver_note()
        self.toast("Windows' screensaver is off" if turning_off else "Windows' screensaver is back on")

    def update_warning(self):
        bad = ERROR_COUNT > 0 or any(line.startswith("[FAIL]") for line in self._health)
        if bad and not self._warn_visible:
            self.warn_label.pack(side="right", padx=(0, 14))
            self._warn_visible = True
        elif not bad and self._warn_visible:
            self.warn_label.pack_forget()
            self._warn_visible = False

    def display_name_for(self, m):
        """Brand and model of the monitor shown as this Windows display, or ''."""
        gdi = str(m.get("device", "")).lower()
        for info in self._displays:
            if info.get("gdi", "").lower() == gdi:
                return display_title(info)
        return ""

    def minimise_options(self):
        return [("all", "All displays")] + [
            (m["device"], monitor_label(m, display_number(m, i + 1), self.display_name_for(m)))
            for i, m in enumerate(list_monitors())]

    def _match_display(self, screen):
        """'Display 2: ASUS XG27ACDMS' when Wallpaper Engine's screen id names a monitor model I recognise."""
        found = re.search(r"(?i)DISPLAY#([A-Z0-9]{7})#", str(screen.get("key", "")))
        if not found:
            return ""
        code = found.group(1).upper()
        for info in self._displays:
            if f"{info.get('brand_code', '')}{info.get('product_code', 0):04X}".upper() == code:
                return f"Display {info.get('number') or '?'}: {display_title(info)}"
        return ""

    def black_screen_options(self):
        """[(key, label)] for 'Go black on': every screen you have, named after the monitor on it, plus 'all'.
        Screen 1 is what Wallpaper Engine numbers 0, Screen 2 is its -monitor 1, and so on."""
        try:
            count = len(windows_screens())
        except Exception:
            log_error("reading the displays")
            count = 0
        options = [("main", screen_choice_label(""))] if not count else [
            ("main" if i == 0 else f"screen{i + 1}", screen_choice_label("" if i == 0 else f"screen{i + 1}"))
            for i in range(count)]
        options.append(("all", "All my displays"))
        return options

    def _match_display(self, screen):
        """'Display 2: ASUS XG27ACDMS' when Wallpaper Engine's screen id names a monitor model I recognise."""
        found = re.search(r"(?i)DISPLAY#([A-Z0-9]{7})#", str(screen.get("key", "")))
        if not found:
            return ""
        code = found.group(1).upper()
        for info in self._displays:
            if f"{info.get('brand_code', '')}{info.get('product_code', 0):04X}".upper() == code:
                return f"Display {info.get('number') or '?'}: {display_title(info)}"
        return ""

    def _black_key(self):
        """The drop-down choice that matches the saved screen, so old settings (a Wallpaper Engine id, a Windows
        display name) land on the right line."""
        if self.all_var.get():
            return "all"
        saved = str(self.black_screen_var.get() or "").strip()
        if not saved or saved.lower() in ("main", "screen1"):
            return "main"
        return f"screen{screen_choice(saved) + 1}"

    def sync_black_combo(self):
        key = self._black_key()
        label = next((l for k, l in self._black_options if k == key), None)
        if label is None:  # a saved screen that isn't known right now (unplugged, or Wallpaper Engine not found)
            label = "Saved screen not found - the main screen will be used"
        self.black_var.set(label)









    def refresh_black_options(self):
        self._black_options = self.black_screen_options()
        self.black_combo.configure(values=[l for _, l in self._black_options])
        self.sync_black_combo()

    def on_black_choice(self):
        """Remember which screen to black out: '' is Wallpaper Engine's first screen, 'screen2' its second, and so
        on. Friendly names are stored rather than a screen id, so the choice survives a monitor being moved."""
        key = next((k for k, l in self._black_options if l == self.black_var.get()), "main")
        self.all_var.set(key == "all")
        self.black_screen_var.set("" if key in ("main", "all") else key)
        self.on_change()

    def _target_key(self):
        return next((k for k, l in self._target_options if l == self.target_var.get()), "")

    def refresh_display_choices(self):
        """Rebuild the drop-downs that list displays (windows to minimise, screen to black out, model target)."""
        self.display_options = self.minimise_options()
        device, label = next((o for o in self.display_options if o[0] == self.s["display"]), self.display_options[0])
        self.s["display"] = device
        self.display_var.set(label)
        self.combo.configure(values=[lbl for _, lbl in self.display_options])
        self.refresh_black_options()
        self._target_options = [("", "Main screen")] + [
            (str(d["number"]), f"Display {d['number']}: {display_title(d)}") for d in self._displays if d.get("number")]
        label = next((l for k, l in self._target_options if k == self.s["display_model_target"]),
                     self._target_options[0][1])
        self.target_var.set(label)
        self.target_combo.configure(values=[l for _, l in self._target_options])
        self.sync_panel_choice()

    def _target_display(self):
        """The one monitor the 'My monitor' card is about, or None if Windows hasn't told us about any."""
        if not self._displays:
            return None
        return self._displays[pick_model_target(self._displays, self._target_key())]

    def _panel_mode_key(self):
        return next((key for key, label in self.panel_modes if label == self.panel_var.get()), "auto")

    def sync_panel_choice(self, reload_box=True):
        """Show the chosen screen's own answers, and in plain words what the app read from it. `reload_box` is off
        while you are typing: filling the box from settings mid-edit would throw away what you just typed."""
        info = self._target_display()
        key = panel_mode(self.s, info) if info else "auto"
        self.panel_var.set(next((label for k, label in self.panel_modes if k == key), self.panel_modes[0][1]))
        if reload_box:
            self.set_model_box(self.typed_model_for(info))
            note = (clean_screen_notes(self.s.get("screen_notes")).get(display_signature(info), {})
                    if info else {})
            self.bought_var.set(note.get("bought", ""))
            self.serial_var.set(note.get("serial", ""))
        if not info:
            self.panel_note.configure(text="Windows hasn't told this app about any monitor yet - press Detect again.")
            return
        verdict = panel_verdict(info, self.display_model_var.get().strip() or info.get("name", ""), key)
        words = {"oled": "an OLED", "woled": "a WOLED", "qd-oled": "a QD-OLED", "lcd": "an LCD",
                 "unknown": "nothing yet"}
        text = (f"What this app reads in {display_title(info)}: {words[verdict['detected']]} - {verdict['detected_why']}.")
        if verdict["forced"]:
            text += f" You told it otherwise, so it uses {words[verdict['kind']]} for this screen."
        self.panel_note.configure(text=text)

    def typed_model_for(self, info):
        """The model number you typed for one particular screen ('' if you never typed one). A number typed for
        one monitor must never describe another, so each screen keeps its own."""
        if not info:
            return self.s.get("display_model", "")
        return clean_display_models(self.s.get("display_models")).get(display_signature(info), "")

    def typed_models(self):
        """The whole per-screen list, with the box's current text put against the screen you're looking at."""
        models = clean_display_models(self.s.get("display_models"))
        info = self._target_display()
        if info:  # nothing detected means there's no screen to attach it to; the box then works on its own
            typed = self.display_model_var.get().strip()[:60]
            models.pop(display_signature(info), None)
            if typed:
                models[display_signature(info)] = typed
        return models

    def set_model_box(self, text):
        """Show a saved model number in the box. The 'you are typing' timer must not treat this as your typing,
        and a number left half-typed for the screen you just left must not be saved against the new one."""
        if self._model_job is not None:
            self.root.after_cancel(self._model_job)
            self._model_job = None
        if self.display_model_var.get() == text:
            return
        self._showing_saved_model = True
        try:
            self.display_model_var.set(text)
        finally:
            self._showing_saved_model = False

    def on_target_screen(self):
        """A different screen was chosen: show that screen's own answers, and remember which one you're on."""
        self.sync_panel_choice()
        self.on_change()
        self.refresh_screen_status()
        self.refresh_mode_note()

    # ---------- the four things the Screens tab can do for you ----------
    def show_screen_numbers(self):
        """Put each screen's own Windows number on that screen for a few seconds, so the drop-downs can be matched
        to the real screens. Nothing is changed and nothing is moved; the windows close themselves."""
        self.close_number_windows()
        plans = screen_number_plans()
        if not plans:
            self.set_status("Windows hasn't told this app about any screen yet - press Detect again.")
            return
        t = self.theme
        try:
            for number, x, y, w, h, primary in plans:
                win = tk.Toplevel(self.root)
                win.overrideredirect(True)
                win.attributes("-topmost", True)
                win.configure(bg=t["bg"], highlightthickness=2, highlightbackground=t["accent"])
                wide, high = 340, 160
                win.geometry(f"{wide}x{high}+{x + (w - wide) // 2}+{y + (h - high) // 2}")
                tk.Label(win, text=f"Display {number}", bg=t["bg"], fg=t["accent"],
                         font=self._font_for(26, bold=True)).pack(pady=(self.pixels(22), 0))
                if primary:
                    tk.Label(win, text="main screen", bg=t["bg"], fg=t["muted"],
                             font=self._font_for(10)).pack()
                self._number_windows.append(win)
        except Exception:
            log_error("showing the screen numbers")
            self.close_number_windows()
            return
        self.root.after(6000, self.close_number_windows)
        self.set_status("Screen numbers shown for a few seconds.")

    def close_number_windows(self):
        for win in self._number_windows:
            try:
                win.destroy()
            except tk.TclError:
                pass
        self._number_windows = []

    def start_burn_in(self):
        """The burn-in check: white, grey, the primaries and black, to look for spots and ghosts."""
        self._pattern_btn, self._pattern_btn_text = self.pattern_btn, "Check my panel for burn-in"
        self.run_test_pattern([(PATTERN_COLORS[name], seconds) for name, seconds in test_pattern_plan()],
                              "burn-in check",
                              "Cover the screen with white, grey, red, green and blue, three seconds each, to "
                              "look for burn-in?\n\nDark spots show on white, uneven patches on grey, and ghosts "
                              "of anything static show in the colours. This is a look, not a fix - the monitor's "
                              "own pixel-clean cycle is the fix.")

    def start_banding(self):
        """The greyscale banding check: grey fields from dark to light, to look for bands on a WOLED."""
        self._pattern_btn, self._pattern_btn_text = self.banding_btn, "Check for greyscale banding"
        self.run_test_pattern([(level_to_grey(level), seconds) for level, seconds in grey_pattern_plan()],
                              "banding check",
                              "Cover the screen with grey fields from dark to light, two seconds each, to look "
                              "for banding?\n\nOn a WOLED, faint horizontal bands or patches in those fields are "
                              "the banding to look for. This is a look, not a fix.")

    def start_dead_pixels(self):
        """The dead-pixel check: every primary in turn, then white and black, to look for dead and stuck pixels."""
        self._pattern_btn, self._pattern_btn_text = self.dead_btn, "Look for dead pixels"
        self.run_test_pattern([(PATTERN_COLORS[name], seconds) for name, seconds in dead_pixel_plan()],
                              "dead pixel check",
                              "Cover the screen with red, green, blue and white, two seconds each, to look for "
                              "dead and stuck pixels?\n\nA dead pixel stays black in every field; a stuck pixel "
                              "stays lit in one colour, so it shows against every field it does not match. Look "
                              "closely while each field is up. This is a look, not a fix: stuck pixels sometimes "
                              "come back with slow flashing images, and a panel's own warranty is what fixes one "
                              "that stays.")

    def run_test_pattern(self, plan, what, question):
        """Cover the chosen screen with a test pattern - or stop it if it is already running. Asked first,
        because a screen going white without warning startles anyone who did not ask for it."""
        if self._pattern:
            self.cancel_test_pattern()
            self.set_status(f"{what.capitalize()} stopped.")
            return
        info = self._target_display()
        device = info.get("gdi", "") if info else ""
        mons = list_monitors()
        mon = (next((m for m in mons if m["device"] == device), None)
               or next((m for m in mons if m["primary"]), None)
               or (mons[0] if mons else None))
        if mon is None:
            self.set_status("Windows hasn't told this app about any screen yet - press Detect again.")
            return
        if not messagebox.askyesno(APP_NAME, question + " Press the button again to stop."):
            return
        try:
            win = tk.Toplevel(self.root)
            win.overrideredirect(True)
            win.attributes("-topmost", True)
            win.configure(bg=plan[0][0])
            win.geometry(f"{mon['w']}x{mon['h']}+{mon['x']}+{mon['y']}")
        except Exception:
            log_error(f"starting the {what}")
            return
        self._pattern = True
        self._pattern_win = win
        self._pattern_plan = plan
        self._pattern_idx = 0
        self._pattern_btn.config(text=f"Stop the {what}")
        self.set_status(f"{what.capitalize()} running - watch the screen.")
        self._pattern_step()

    def _pattern_step(self):
        if not self._pattern or self._pattern_win is None:
            return
        color, seconds = self._pattern_plan[self._pattern_idx]
        try:
            self._pattern_win.configure(bg=color)
        except tk.TclError:  # the window has gone: the app is closing, or the screen changed under it
            self.cancel_test_pattern()
            return
        self._pattern_idx += 1
        wait = int(seconds * 1000)
        if self._pattern_idx >= len(self._pattern_plan):
            self.root.after(wait, self.cancel_test_pattern)
        else:
            self.root.after(wait, self._pattern_step)

    def cancel_test_pattern(self):
        self._pattern = False
        win, self._pattern_win = self._pattern_win, None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass
        if self._pattern_btn is not None:
            self._pattern_btn.config(text=self._pattern_btn_text)
            self._pattern_btn = None

    def refresh_screen_status(self):
        """The pixel-care line under the advice buttons: how long the chosen screen has been lit, and whether it
        is time for its pixel-clean cycle."""
        info = self._target_display()
        if not info:
            self.set_text(self.rest_note, "Detect a screen first, and this app can start counting its lit hours.")
            return
        hours = float(self.stats.get("rest", {}).get(display_signature(info), 0.0))
        if hours >= REST_REMINDER_HOURS:
            self.set_text(self.rest_note,
                          f"{display_title(info)} has been lit for {hours:.0f} hours - past the "
                          f"{REST_REMINDER_HOURS}-hour guide. Run its pixel-clean cycle (your manual says how), "
                          f"then press Reset lit hours.")
        else:
            left = REST_REMINDER_HOURS - hours
            more = "almost there" if left < 1 else f"about {left:.0f} more to go"
            self.set_text(self.rest_note,
                          f"{display_title(info)} has been lit for {hours:.0f} hours. The reminder comes at "
                          f"{REST_REMINDER_HOURS} - {more}.")

    def reset_rest_hours(self):
        """Forget the lit hours counted for the chosen screen - for after its pixel-clean cycle has actually run,
        so the count starts again from where the panel is."""
        info = self._target_display()
        if not info:
            return
        if not messagebox.askyesno(APP_NAME, f"Forget the lit hours counted for {display_title(info)}?\n\n"
                                             "Do this after its pixel-clean cycle has run, not before."):
            return
        self.stats.setdefault("rest", {}).pop(display_signature(info), None)
        self.stats.setdefault("reminded", {}).pop(display_signature(info), None)  # the cycle ran: count again
        self.save_stats()
        self.refresh_screen_status()

    def open_display_settings_clicked(self):
        if not open_display_settings():
            self.set_status("Windows would not open its Display settings - open Settings, System, Display "
                            "yourself.")

    def refresh_mode_note(self):
        """The 'Resolution and refresh' card: what the chosen screen is running at right now, and whether it could
        be running at more. It asks Windows, so only when the page is looked at or a screen is picked."""
        info = self._target_display()
        device = info.get("gdi", "") if info else ""
        if not device:
            self.set_text(self.mode_note, "Windows hasn't told this app about any screen yet - press Detect again.")
            return
        current = current_mode(device)
        if not current:
            self.set_text(self.mode_note, "Windows won't say what this screen is running at right now.")
            return
        width, height, hz = current
        head = f"{display_title(info)} is running at {width}x{height}" + (f", {hz} Hz." if hz else ".")
        lines = mode_verdict(device)
        self.set_text(self.mode_note, head + (" " + " ".join(lines) if lines else " Nothing here needs changing."))

    def on_panel_choice(self):
        """Keep this screen's 'its panel is' answer; every other screen keeps its own."""
        info = self._target_display()
        key = self._panel_mode_key()
        overrides = clean_panel_overrides(self.s.get("panel_overrides"))
        if info:  # nothing detected, so there is no screen to attach the answer to - just leave the list alone
            overrides.pop(display_signature(info), None)
            if key != "auto":
                overrides[display_signature(info)] = key
        self.s["panel_overrides"] = overrides
        self.s["panel_split_note"] = True  # you've used the per-screen answers, so stop explaining them
        self.on_display_option()

    def on_screen_notes(self):
        """Keep the purchase date and the serial against the chosen screen; empty means unknown again."""
        info = self._target_display()
        notes = clean_screen_notes(self.s.get("screen_notes"))
        if info:  # nothing detected means there is no screen to attach the notes to
            typed = self.bought_var.get().strip()
            bought = parse_bought_date(typed) if typed else ""
            if typed and not bought:
                # never quietly drop what was typed: say why it was not kept, and keep the box as it is
                self.set_status("That isn't a date this app can read - write it the way your Windows shows "
                                "dates, or as year-month-day, for example 2024-03-15.")
                return
            serial = self.serial_var.get().strip()[:40]
            notes.pop(display_signature(info), None)
            if bought or serial:
                notes[display_signature(info)] = {"bought": bought, "serial": serial}
            self.s["screen_notes"] = notes
            self.on_change()

    def refresh_display_info(self):
        """Read the brand and model of the connected monitors from Windows and show the advice."""
        try:
            self._displays = read_display_edids()
        except Exception:
            log_error("detecting the monitors")
            self._displays = []
        self._displays_loaded = True
        self.adopt_old_display_model()
        self.refresh_display_choices()
        self.render_display_report()
        self.refresh_screen_status()  # both of these read the list that was just refreshed
        self.refresh_mode_note()

    def adopt_old_display_model(self):
        """An older version kept one model number for every screen. Give it to the screen it was aimed at, so it
        doesn't end up describing a different monitor the next time you pick one."""
        if self.s.get("display_models_seeded") or not self._displays:
            return
        typed = str(self.s.get("display_model", "")).strip()[:60]
        self.s["display_models_seeded"] = True
        if not typed or clean_display_models(self.s.get("display_models")):
            save_settings(self.s)
            return
        info = self._displays[pick_model_target(self._displays, self.s.get("display_model_target", ""))]
        self.s["display_models"] = {display_signature(info): typed}
        save_settings(self.s)

    def _per_screen_note(self):
        """True until the Screens tab has explained, once, that each screen now answers for itself."""
        return self.s.get("panel_type", "auto") != "auto" and not self.s.get("panel_split_note")

    def render_display_report(self):
        """Fill the advice box: each screen judged on its own, then the care steps for the ones that need them."""
        explain = self._per_screen_note()
        try:
            text = build_display_report(self._displays, self.s, bool(self.taskbar.get()),
                                        max(1, len(list_monitors())), self.display_model_var.get(), explain)
        except Exception:
            log_error("describing the display")
            text = ("Something went wrong while describing your display - press Details at the top of the "
                    "window to read the log.")
        self.display_text.delete("1.0", "end")
        self.display_text.insert("1.0", text)
        if explain:
            self.s["panel_split_note"] = True
            save_settings(self.s)

    def _model_typed(self, *_):
        """Called on every keystroke in the model box; updates the advice once you pause. Filling the box from
        settings (when you pick another screen) is not typing, and must not re-save that number for it."""
        if self._showing_saved_model:
            return
        if self._model_job is not None:
            self.root.after_cancel(self._model_job)
        self._model_job = self.root.after(700, self._model_typed_done)

    def _model_typed_done(self):
        self._model_job = None
        self.on_display_option()

    def on_display_option(self):
        # reload_box is off: this runs while you type, and filling the box from settings would wipe the keystrokes
        self.sync_panel_choice(reload_box=False)
        self.on_change()
        self.render_display_report()

    def lookup_manual(self):
        """Open a web search for this monitor's manual, so you can follow the steps for your exact model."""
        words = self._brand_model_words()
        query = (f"{words} user manual OLED care presence proximity sensor" if words.strip()
                 else "monitor user manual OLED care presence proximity sensor")
        webbrowser.open("https://www.google.com/search?q=" + quote_plus(query))

    def _brand_model_words(self):
        """'ASUS XG27ACDMS'-shaped words for the chosen screen: its brand and model number, from the box if you
        typed one, from its own data if you did not."""
        info = (self._displays[pick_model_target(self._displays, self.s["display_model_target"])]
                if self._displays else {})
        typed = self.display_model_var.get().strip()
        brand = identify_brand(typed, info.get("brand", "")) if typed else info.get("brand", "")
        model = typed or info.get("name", "")
        return model if (not brand or model.upper().startswith(brand.upper())) else f"{brand} {model}"

    def lookup_warranty(self):
        """Open a web search for this screen's maker's warranty and RMA page: the search lands on the right country
        and the current page, which a saved link would not."""
        webbrowser.open("https://www.google.com/search?q="
                        + quote_plus(warranty_search_query(self._brand_model_words())))

    def apply_recommended(self):
        changes = recommended_settings(max(1, len(list_monitors())))
        if self.s["black_screen"]:  # you picked one screen to black out - don't override that with 'all screens'
            changes.pop("black_all_screens", None)
        if not messagebox.askyesno(APP_NAME, "Apply the recommended settings for an OLED screen?\n\n"
                                             "This turns on: the black screen after 2 minutes, hiding desktop icons "
                                             "and the taskbar while black, turning the display off after 10 minutes, "
                                             "pausing during games and calls. It also turns on "
                                             "Windows' 'Automatically hide the taskbar'."):
            return
        self.s.update(changes)
        self.push_settings_to_ui()
        if not self.taskbar.get():
            self.taskbar.set(True)
            self.on_taskbar()
        self.render_display_report()

    def install_status_text(self):
        if not FROZEN:
            return "Installing only works from the packaged .exe (build it with build_exe.bat)."
        installed = INSTALL_DIR / f"{APP_NAME}.exe"
        if not installed.exists():
            return "Not installed - this copy runs from wherever you saved it."
        if Path(sys.executable).resolve() == installed.resolve():
            return f"Installed at {installed}"
        return f"Installed at {installed} (this copy is running from somewhere else)"

    def install_clicked(self):
        """Hand over to a separate installer process, then close - the installed copy starts when it is done."""
        if not FROZEN:
            return
        try:
            subprocess.Popen([sys.executable, "--install"], creationflags=0x08000000)
        except OSError as e:
            log_error("starting the installer")
            messagebox.showerror(APP_NAME, f"Couldn't start the installer:\n{e}")
            return
        self.root.after(300, self.quit)

    def uninstall_clicked(self):
        """Hand over to a separate uninstaller process (it asks you to confirm), then close."""
        if not FROZEN:
            return
        try:
            subprocess.Popen([sys.executable, "--uninstall"], creationflags=0x08000000)
        except OSError as e:
            log_error("starting the uninstaller")
            messagebox.showerror(APP_NAME, f"Couldn't start the uninstaller:\n{e}")
            return
        self.root.after(300, self.quit)

    def open_log(self):
        """Show the log, and leave a dated copy where the person asking for help can grab it: finding %APPDATA%
        should never be the first step of getting help."""
        try:
            copy = save_log_copy()
        except OSError:
            copy = None
        try:
            os.startfile(str(LOG_FILE))  # Windows only
        except (OSError, AttributeError):
            messagebox.showinfo(APP_NAME, f"The log file is here:\n{LOG_FILE}")
            return
        self.set_status(f"Log opened - a dated copy is here: {copy}" if copy else "Log opened.")

    # ----- transparent taskbar, text size and window size -----
    def on_clear_toggle(self):
        if self.clear_var.get() and taskbar_is_xaml():
            self.show_clear_note("Windows 11 draws the taskbar with XAML inside Explorer and paints its own look "
                                 "back over the clear call, so this alone will not make it fully see-through - "
                                 "the TranslucentTB button on this card is the dependable route. The call is "
                                 "kept all the same: it is what Windows 10 machines need, and with the fade "
                                 "option it can still help here.")
        elif self.clear_var.get() and taskbar_hidden():
            self.show_clear_note("Your taskbar is set to auto-hide, so the clear look only shows in the thin strip "
                                 "that appears at the screen edge. Untick 'Hide the taskbar (auto-hide)' above to see "
                                 "it all the time.")
        self.on_change()

    def on_fade_toggle(self):
        self.on_change()

    def _effect(self, on):
        """Switch the taskbar look on or off. The two layers stack on purpose: the clear call strips away
        Windows' own background material and the fade strips the haze that stays over it on 24H2 and newer, so
        both together are what makes the bar really see-through. With nothing ticked the button still tries the
        clear look, which is what it is there for."""
        clear, fade = self.clear_var.get(), self.fade_var.get()
        if not (clear or fade):
            clear = True
        if clear:
            set_taskbar_clear(on, int(self.tint.get()))
        if fade:
            set_taskbar_fade(on, int(self.fade_level.get()))

    def check_taskbar_clear(self):
        """Ask Windows for the effect, then look at the screen to see whether it took. Without and with are
        measured alternately (off, on, off, on, off, on) because a single before/after pair is fooled by a moving
        wallpaper or a clock ticking in the bar - which is exactly what made this report a failure on builds where
        the effect actually works."""
        if self._check_plan:
            return
        if taskbar_is_xaml() and find_translucenttb()["installed"]:
            self._check_ttb()  # the bar is XAML-drawn: toggle TranslucentTB's look instead of a call it ignores
            return
        self._check_gaps, self._check_applied = {"off": [], "on": []}, False
        # Auto-hide parks the bar the moment the mouse moves away, so whenever it is on the whole check runs
        # with the bar held out - not only when it happened to be parked at the press. Held out it can slide
        # back in between readings, and then there are no colours to read at all.
        self._check_reveal = taskbar_hidden()
        plan = [(lambda: set_taskbar_hidden(False), 1300)] if self._check_reveal else []
        for _ in range(3):
            for on in (False, True):
                plan.append((lambda on=on: self._effect_step(on), 1000))  # Windows repaints the bar late
                plan.append((self._collect_gap, 0))
        plan.append((self._finish_check, 0))
        self._check_plan = plan
        self.show_clear_note("Checking... the taskbar changes a few times"
                             + (", and shows itself for a moment because it is set to auto-hide"
                                if self._check_reveal else "") + ".")
        self.root.after(60, self._check_step)

    def _effect_step(self, on):
        self._check_applied = on
        self._effect(on)

    def _check_step(self):
        action, wait = self._check_plan.pop(0)
        try:
            action()
        except Exception as e:
            self._check_plan = []
            self.show_clear_note(f"The check couldn't finish: {e}")
            return
        if self._check_plan:
            self.root.after(wait or 60, self._check_step)

    def _collect_gap(self):
        gap = translucency_gap()
        if gap >= 0:
            self._check_gaps["on" if self._check_applied else "off"].append(gap)
        done = len(self._check_gaps["off"]) + len(self._check_gaps["on"])
        self.show_clear_note(f"Measuring... {done} of 6 readings"
                             + (" (couldn't read the bar - is it hidden behind something?)" if gap < 0 else ""))

    def _finish_check(self):
        every = bool(self.clear_var.get() or self.fade_var.get())
        self._effect(every)  # leave the bar as the settings say, not as the test left it
        visible = bar_is_shown()  # before auto-hide goes back: the failure message needs to know what was seen
        if self._check_reveal:
            set_taskbar_hidden(True)  # auto-hide back the way you had it
        off, on = median(self._check_gaps["off"]), median(self._check_gaps["on"])
        build = windows_build()
        if off < 0 or on < 0:
            self._clear_result = "couldn't read the taskbar"
            why = ("the bar was out of sight while the readings were taken - auto-hide parks it as soon as the "
                   "mouse moves away" if not visible else
                   "a full-screen game or a locked screen was in the way")
            self.show_clear_note(f"Nothing could be measured (Windows build {build}) - the bar's colours could "
                                 f"not be read: {why}. Press the button again with the bar in view.")
            return
        seen = [g for g in self._check_gaps["on"] if g >= 0]
        self._look_min, self._look_ref = (min(seen) if seen else None), time.monotonic()
        mode = " + ".join(name for name, ticked in (("clear", self.clear_var.get()),
                                                   ("fade", self.fade_var.get())) if ticked) or "clear"
        self._clear_result = f"{mode}: {off} solid -> {on} see-through"
        gain = round(off - on, 1)
        if gain >= 8:
            self.show_clear_note(f"Windows honours it on build {build}: the bar measures {off} (solid) without the "
                                 f"{mode} and {on} (see-through) with it. Windows sometimes paints its own look back "
                                 "over the bar, so this app checks every few seconds and re-applies it.")
        elif off < 12:
            self.show_clear_note(f"Can't tell on this desktop (build {build}): the wallpaper next to the bar is the "
                                 f"same colour as the bar itself ({off} without, {on} with), so there is nothing to "
                                 "compare against. Run this again with a bright wallpaper behind the taskbar.")
        elif self.fade_var.get():
            self.show_clear_note(f"Neither layer changed the bar on build {build} ({off} without, {on} with). Raise "
                                 "'Taskbar visibility' back up a bit and check again; if it still does nothing, the "
                                 "'Hide the taskbar' options are the dependable way to get the bar out of the way.")
        else:
            self.show_clear_note(f"Windows build {build} is not changing the bar ({off} without, {on} with - no "
                                 "difference). Ticking the fade option as well usually does make it see-through, "
                                 "because it uses a different Windows feature; 'Hide the taskbar' always works.")

    def show_clear_note(self, text):
        self.clear_note.config(text=text)

    # ----- the TranslucentTB hand-off (Windows 11's XAML taskbar) -----
    def refresh_ttb_note(self, ttb=None):
        """What the Taskbar card says about TranslucentTB right now: the XAML truth, and whether the button
        hands over to an installed, running copy or opens the Store page instead."""
        if not getattr(self, "ttb_note", None):
            return
        ttb = ttb or find_translucenttb()
        truth = ("Windows 11 draws the taskbar with XAML inside Explorer, and Windows paints its own look back "
                 "over this app's clear call - a fully see-through bar is TranslucentTB's job: it restyles the "
                 "bar from inside Explorer. This app never puts code inside Explorer, so it hands the job over "
                 "instead.")
        if not ttb["installed"]:
            self.ttb_button.config(text="Get TranslucentTB")
            if winget_available():
                self.ttb_note.config(text=truth + " TranslucentTB is not installed on this PC; the button asks "
                                     "before installing it with winget - free and open source, for your user "
                                     "only - and carries on with the see-through bar.")
            else:
                self.ttb_note.config(text=truth + " TranslucentTB is not installed on this PC, and winget is "
                                     "not available either; the button opens its Microsoft Store page (free).")
        elif ttb["running"]:
            self.ttb_button.config(text="Use TranslucentTB")
            self.ttb_note.config(text=truth + " TranslucentTB is running: the button sets its desktop look to "
                                 "fully clear - it reloads about a second after the save, no clicking in its "
                                 "tray menu - then measures the bar.")
        else:
            self.ttb_button.config(text="Use TranslucentTB")
            self.ttb_note.config(text=truth + " TranslucentTB is installed but not running: the button starts "
                                 "it, sets its desktop look to fully clear, then measures the bar.")

    def on_ttb_handoff(self):
        """One click from this app to the see-through bar: TranslucentTB installed - or installed on the spot,
        with the person's yes - started if it was not, its settings file asked for the fully clear look, and the
        result measured with this app's own on-screen readings. Nothing goes into Explorer and no TranslucentTB
        file is touched beyond its settings - the hand-over is that file, which the running app reloads by
        itself."""
        ttb = find_translucenttb()
        self.refresh_ttb_note(ttb)
        if not ttb["installed"]:
            self._ttb_offer_install()
            return
        self._ttb_write_and_measure(ttb)

    def _ttb_write_and_measure(self, ttb):
        """The part of the hand-off that is the same whether TranslucentTB was there all along or was just
        installed: its settings file asked for the fully clear look, the app running, the bar measured."""
        ok, message = set_ttb_desktop_clear()
        if not ok:
            self.show_clear_note(message)
            return
        if not ttb["running"]:
            self.show_clear_note("Starting TranslucentTB...")
            if not launch_translucenttb(ttb):
                self.show_clear_note("TranslucentTB's settings are set to the fully clear look, but it could "
                                     "not be started - open it from the Start menu and the bar goes see-through "
                                     "as soon as it runs.")
                return
            self._ttb_wait_left = 16  # up to 8 seconds for the app to appear, asked half a second at a time
            self.root.after(500, self._ttb_wait)
            return
        self.show_clear_note("TranslucentTB is running and its settings now ask for the fully clear look; the "
                             "bar reloads them in about a second. Measuring next...")
        self.root.after(1400, self._check_ttb)

    def _ttb_offer_install(self):
        """TranslucentTB is not there: ask, then install it with winget - the free, open-source tool from its
        own project's package - and carry on with the hand-off. The question is the consent: nothing is
        downloaded before a yes. Without winget this PC falls back to the Microsoft Store page, which needs one
        click there instead."""
        if self._ttb_install_busy:
            return
        if not winget_available():
            self.show_clear_note("TranslucentTB is not installed on this PC, and winget - the command line "
                                 "this app installs programs with - is not either. The button has opened its "
                                 "Microsoft Store page: install it there (free), then press the button again.")
            self._open_ttb_store_page()
            return
        if not messagebox.askyesno(
                APP_NAME,
                "TranslucentTB is not installed on this PC.\n\n"
                "Install it now? It is free and open source, installed from its own project's package in "
                "winget's repository, for your user only - no administrator prompt appears.\n\n"
                "Press Yes to install it and carry on with the see-through bar."):
            self.show_clear_note("Nothing was installed. Press the button again to be asked, or get "
                                 "TranslucentTB from the Microsoft Store or its GitHub page yourself.")
            return
        self.show_clear_note("Installing TranslucentTB - the download is a few megabytes, and winget works on "
                             "it out of sight until it is done...")
        self._ttb_install_busy = True
        threading.Thread(target=self._ttb_install_worker, daemon=True).start()

    def _ttb_install_worker(self):
        """winget runs out of a thread: the window must never wait on a download."""
        try:
            result = install_translucenttb()
        except Exception as e:  # the thread must never die silently: the card has to say something
            log(f"installing TranslucentTB failed: {type(e).__name__}: {e}")
            result = (False, f"installing TranslucentTB failed: {type(e).__name__}: {e}")
        self._ttb_install_result = result

    def _ttb_install_done(self, ok, message):
        if not ok:
            self.show_clear_note(f"{message} The button has opened its Microsoft Store page - installing from "
                                 "there needs one click, and the rest of the hand-over works the same.")
            self._open_ttb_store_page()
            return
        ttb = find_translucenttb()
        self.refresh_ttb_note(ttb)
        if not ttb["installed"]:
            self.show_clear_note("winget said TranslucentTB is installed, but the package is not on this PC - "
                                 "check the Start menu, then press the button again.")
            return
        self._ttb_write_and_measure(ttb)

    def _open_ttb_store_page(self):
        try:
            os.startfile(f"ms-windows-store://pdp/?productid={TTB_STORE_ID}")
        except OSError:
            webbrowser.open(f"https://www.microsoft.com/store/productId/{TTB_STORE_ID}")

    def _ttb_wait(self):
        """Waiting for a just-started TranslucentTB to appear; the measurement starts the moment it does."""
        if TTB_EXE in running_exe_names():
            self._check_ttb()
            return
        self._ttb_wait_left -= 1
        if self._ttb_wait_left > 0:
            self.root.after(500, self._ttb_wait)
            return
        self.show_clear_note("TranslucentTB's settings are set to the fully clear look, but the app did not "
                             "start - open it from the Start menu; the bar goes see-through as soon as it runs.")

    def _check_ttb(self):
        """The same before/after check run through TranslucentTB itself: the bar is measured with its settings
        file asking for solid (opaque) and for see-through (clear), alternating, because a single pair is fooled
        by a moving wallpaper or a ticking clock. When it ends the desktop look goes back to whatever the file
        asked for before - the check measures the look, it does not change what you keep."""
        if self._ttb_plan:
            return
        _path, _data, err = _ttb_settings()
        if err:
            self.show_clear_note(f"TranslucentTB's settings file {err} - the check cannot run. Fix it from "
                                 "TranslucentTB's tray icon (Advanced > Edit settings).")
            return
        accent = ttb_desktop_accent()
        self._ttb_restore = accent if accent in TTB_ACCENTS else "clear"
        self._ttb_gaps = {"solid": [], "clear": []}
        self._ttb_reveal = taskbar_hidden()  # the same hold as the plain check: auto-hide on means the bar is
        # held out for the whole check, and put back the way it was when it ends
        plan = [(lambda: set_taskbar_hidden(False), 1300)] if self._ttb_reveal else []
        for _ in range(3):
            for accent_asked, key in (("opaque", "solid"), ("clear", "clear")):
                plan.append((lambda accent_asked=accent_asked: set_ttb_desktop_clear(accent_asked), 1300))
                plan.append((lambda key=key: self._ttb_collect(key), 0))
        plan.append((self._ttb_finish, 0))
        self._ttb_plan = plan
        self.show_clear_note("Checking... TranslucentTB changes the bar's look a few times"
                             + (" and shows the bar for a moment because it is set to auto-hide"
                                if self._ttb_reveal else "") + ".")
        self.root.after(60, self._ttb_step)

    def _ttb_step(self):
        action, wait = self._ttb_plan.pop(0)
        try:
            action()
        except Exception as e:
            self._ttb_plan = []
            self.show_clear_note(f"The check couldn't finish: {e}")
            return
        if self._ttb_plan:
            self.root.after(wait or 60, self._ttb_step)

    def _ttb_collect(self, key):
        gap = translucency_gap()
        if gap >= 0:
            self._ttb_gaps[key].append(gap)
        done = sum(len(v) for v in self._ttb_gaps.values())
        self.show_clear_note(f"Measuring... {done} of 6 readings"
                             + (" (couldn't read the bar - is it hidden behind something?)" if gap < 0 else ""))

    def _ttb_finish(self):
        visible = bar_is_shown()  # before auto-hide goes back: the failure message needs to know what was seen
        if self._ttb_reveal:
            set_taskbar_hidden(True)  # auto-hide back the way you had it
        set_ttb_desktop_clear(accent=self._ttb_restore)  # the look the settings file asked for before the check
        solid, clear = median(self._ttb_gaps["solid"]), median(self._ttb_gaps["clear"])
        build = windows_build()
        if solid < 0 or clear < 0:
            self._clear_result = "TranslucentTB check: couldn't read the taskbar"
            why = ("the bar was out of sight while the readings were taken - auto-hide parks it as soon as the "
                   "mouse moves away" if not visible else
                   "a full-screen game or a locked screen was in the way")
            self.show_clear_note(f"Nothing could be measured (Windows build {build}) - {why}. Press the button "
                                 "again with the bar in view.")
            return
        seen = [g for g in self._ttb_gaps["clear"] if g >= 0]
        self._look_min, self._look_ref = (min(seen) if seen else None), time.monotonic()
        gain = round(solid - clear, 1)
        self._clear_result = f"TranslucentTB: {solid} solid -> {clear} see-through"
        if gain >= 8:
            self.show_clear_note(f"TranslucentTB makes the bar see-through on build {build}: it measures {solid} "
                                 f"(solid) while its settings ask for opaque and {clear} (see-through) while they "
                                 f"ask for clear. The settings file holds '{self._ttb_restore}' again - the look "
                                 "you had - and TranslucentTB keeps it; this app only measures it.")
        elif solid < 12:
            self.show_clear_note(f"Can't tell on this desktop (build {build}): the wallpaper next to the bar is "
                                 f"the same colour as the bar itself ({solid} solid, {clear} see-through). Run "
                                 "this again with a bright wallpaper behind the taskbar.")
        else:
            self.show_clear_note(f"TranslucentTB changed the bar by only {gain} on build {build} ({solid} solid, "
                                 f"{clear} see-through). Check its tray icon still shows Clear for the desktop, "
                                 "and that no other taskbar app is fighting it.")

    def apply_taskbar_clear(self):
        clear, fade = self.s["taskbar_clear"], self.s["taskbar_fade"]
        try:
            if clear:
                set_taskbar_clear(True, self.s["taskbar_opacity"])
            elif self._clear_applied:
                set_taskbar_clear(False)
            if fade:
                set_taskbar_fade(True, self.s["taskbar_fade_level"])
            elif self._fade_applied:
                set_taskbar_fade(False)
        except Exception:
            pass
        if clear != self._clear_applied:
            self._look_min = None  # a different setting - learn what the new look measures from scratch
        self._clear_applied, self._fade_applied = clear, fade

    def taskbar_rebuilt(self):
        """True when Windows has made a new taskbar window since last time (Explorer restarted, a shell update,
        the bar moved to another screen): whatever was put on the old window went away with it."""
        hwnd = user32.FindWindowW("Shell_TrayWnd", None)
        rebuilt = bool(hwnd and self._tray_hwnd and hwnd != self._tray_hwnd)
        if hwnd:
            self._tray_hwnd = hwnd
        return rebuilt

    def clear_look_is_lost(self):
        """Has the bar gone solid again even though the effect is on? Windows paints its own look back over the
        bar now and then, and since 26H2 it does so more often. What counts as solid is learned while running -
        the most see-through reading seen so far is the reference - so nothing needs calibrating per desktop.
        Says False (leaving it to the plain timer) whenever a reading would mean nothing: screen black, bar out
        of sight, or colours that cannot be read."""
        if self.is_black or self._fade_win is not None or not bar_is_shown():
            return False
        gap = translucency_gap()
        if gap < 0:
            return False
        self._look_last = gap
        if self._look_min is None or gap < self._look_min or time.monotonic() - self._look_ref > 600:
            # The reference is the lowest reading seen lately, re-learned every ten minutes because the
            # wallpaper behind the bar drifts over the hours.
            self._look_min, self._look_ref = gap, time.monotonic()
            return False
        if gap <= self._look_min + 14:
            return False
        time.sleep(0.2)  # it looks solid: look again before re-applying, as one bright wallpaper frame can do this
        again = translucency_gap()
        if again >= 0:
            self._look_last = gap = min(gap, again)
        return gap > self._look_min + 14

    def reapply_taskbar_effects(self):
        now = time.monotonic()
        if not (self._clear_applied or self._fade_applied):
            return
        rebuilt, lost = self.taskbar_rebuilt(), self.clear_look_is_lost()
        if rebuilt or lost or now - self._last_accent >= 30:  # re-applying can blink, so never just in case
            self._last_accent = now
            if self._clear_applied:
                set_taskbar_clear(True, self.s["taskbar_opacity"])
            if self._fade_applied:
                set_taskbar_fade(True, self.s["taskbar_fade_level"])  # only touches Windows if the fade was lost
            if lost:
                self._look_min = None  # measure the freshly applied look again
                log(f"taskbar had gone solid again (measured {self._look_last}) - the effect was re-applied")
            elif rebuilt:
                log("Windows made a new taskbar window - the taskbar effect was re-applied")

    def apply_scale(self):
        """Scale all text (and so the whole window) by the 'Text size' setting."""
        self.scale = max(0.5, self.s["ui_scale"] / 100)
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont", "TkCaptionFont",
                     "TkSmallCaptionFont", "TkIconFont", "TkTooltipFont", "TkFixedFont"):
            try:
                font = tkfont.nametofont(name)
            except tk.TclError:
                continue
            base = self._base_fonts.setdefault(name, font.cget("size"))
            new = int(round(base * self.scale))
            font.configure(size=new if new else base)
        for key, font in list(self._fonts.items()):  # the named fonts this window made for itself
            try:
                font.configure(size=max(7, int(round(self._font_bases[key] * self.scale))))
            except tk.TclError:
                del self._fonts[key]
        wide, tall = self._page_size()  # the pages set the window's size, so they have to grow with the words
        for canvas in self._tab_canvas.values():
            try:
                canvas.configure(width=wide, height=tall)
            except tk.TclError:
                pass

    def refit(self):
        """Smallest allowed window = what the content needs at this text size; grow the window if it's smaller."""
        self.root.update_idletasks()
        # at a huge text size the content can outgrow the screen: the window must stay usable, and pages scroll.
        # Never narrower than two comfortable columns, because squeezing them to a strip each is worse than scrolling
        need_w = max(self.pixels(520), min(self.root.winfo_reqwidth(), self.root.winfo_screenwidth() - 40))
        need_h = min(self.root.winfo_reqheight(), self.root.winfo_screenheight() - 80)
        self.root.minsize(need_w, need_h)
        cur_w, cur_h = self.root.winfo_width(), self.root.winfo_height()
        self.root.geometry(f"{max(cur_w, need_w)}x{max(cur_h, need_h)}")
        self.need_wraps()  # the new geometry is only applied after this returns, and that is the width to use

    def update_wraps(self):
        """Text wraps to the width it is really given, so a long sentence re-wraps when you drag the window's edge
        instead of leaving a column of air beside it. The width is worked out from the page, not from the card:
        a card is as wide as its text wants to be, so asking it would be going in circles."""
        if self.root.winfo_width() < 50:
            return
        page_width = {}
        for widget, frame, wide, inset in self._wraps:
            try:
                key = str(frame)
                if key not in page_width:
                    measured = frame.winfo_width()
                    # a page that is not showing yet reports no width, so assume the window it lives in; the real
                    # number arrives with the page's first Configure and this runs again for it
                    page_width[key] = measured if measured > 20 else self.root.winfo_width()
                content = page_width[key] - self.pixels(2 * self.PAGE_PAD)
                if getattr(frame, "_bd_page", False):  # a page: cards fill it, or half of it
                    if wide:
                        half = self.pixels(self.COLUMN_GAP) // 2
                        room = (content - 2 * half) // 2 - self.pixels(2 * self.CARD_PAD)
                    else:
                        room = content - self.pixels(2 * self.CARD_PAD)
                else:  # the header, or a window of its own: the frame is what it is
                    room = page_width[key]
                room = max(int(140 * self.scale), min(room - self.pixels(inset), self.pixels(self.MAX_LINE)))
                if int(widget.cget("wraplength") or 0) != room:  # writing the same number again would fire another
                    widget.configure(wraplength=room)            # Configure, and fitting a page asks for this again
            except tk.TclError:
                pass

    def restore_window_size(self):
        size = self.s.get("window_size")
        try:
            w, h = int(size[0]), int(size[1])
        except (TypeError, ValueError, IndexError):
            return
        min_w, min_h = self.root.minsize()
        w = max(min_w, min(w, self.root.winfo_screenwidth()))
        h = max(min_h, min(h, self.root.winfo_screenheight()))
        self.root.geometry(f"{w}x{h}")

    def save_window_size(self):
        self._save_job = None
        try:
            if self.root.state() == "normal":
                self.s["window_size"] = [self.root.winfo_width(), self.root.winfo_height()]
                save_settings(self.s)
        except tk.TclError:
            pass

    def on_resize(self, event):
        if event.widget is not self.root:
            return
        self.update_wraps()
        if self._save_job:
            self.root.after_cancel(self._save_job)
        self._save_job = self.root.after(800, self.save_window_size)  # remember the size once dragging stops

    def on_scale(self):
        self.s["ui_scale"] = int(self.scale_slider.get())
        save_settings(self.s)
        self.apply_scale()
        self.apply_theme()  # the tabs and buttons draw with these fonts too
        self.refit()  # ...so only now is it known how big the window has to be

    # ----- extras: desktop icons, taskbar, display power, snooze, tray -----
    def _sleep_minutes(self):
        try:
            return max(1, min(240, int(self.sleep_min.get())))
        except (ValueError, tk.TclError):
            return self.s["sleep_minutes"]

    def save_ui_state(self):
        """Note what we've temporarily changed so it can be undone even if the app is closed unexpectedly."""
        try:
            if self.icons_hidden or self.taskbar_forced:
                UI_STATE_FILE.write_text(json.dumps({"icons": self.icons_hidden, "taskbar": self.taskbar_forced}),
                                         encoding="utf-8")
            else:
                UI_STATE_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    def recover_ui(self):
        if not UI_STATE_FILE.exists():
            return
        try:
            state = json.loads(UI_STATE_FILE.read_text(encoding="utf-8"))
            if state.get("icons"):
                set_desktop_icons(True)
            if state.get("taskbar"):
                set_taskbar_hidden(False)
        except (OSError, ValueError):
            pass
        UI_STATE_FILE.unlink(missing_ok=True)

    def hide_extras(self):
        """Called when the screen goes black."""
        try:
            if self.s["hide_icons"] and not self.icons_hidden and desktop_icons_visible():
                set_desktop_icons(False)
                self.icons_hidden = True
            if self.s["taskbar_while_black"] and not self.taskbar_forced and not taskbar_hidden():
                set_taskbar_hidden(True)
                self.taskbar_forced = True
        except Exception:
            pass
        self.black_since = time.monotonic()
        self.display_is_off = False
        self.save_ui_state()

    def show_extras(self):
        """Undo whatever hide_extras did."""
        try:
            if self.icons_hidden:
                set_desktop_icons(True)
            if self.taskbar_forced:
                set_taskbar_hidden(False)
        except Exception:
            pass
        self.icons_hidden = False
        self.taskbar_forced = False
        self.display_is_off = False
        self.save_ui_state()

    def set_snooze(self, minutes):
        """Hold the black screen off for a while, or stop holding it (0). The window's button and the tray's menu
        both come through here, so 'snoozed' means exactly one thing however it was asked for."""
        self.snooze_until = time.monotonic() + minutes * 60 if minutes else 0.0
        if minutes and self.is_black:
            self.end_black()  # you have just asked for no black screen; do not leave one up
        log(f"snooze {'for ' + str(minutes) + ' min' if minutes else 'ended'}")

    def _snooze_left(self):
        """Whole minutes of snooze left (rounded up), or 0 when there is none."""
        left = self.snooze_until - time.monotonic()
        return int(left / 60) + 1 if left > 0 else 0

    def toggle_snooze(self):
        """The window's button: an hour off, or back to normal if it is already off."""
        self.set_snooze(0 if self._snooze_left() else 60)

    def start_tray(self):
        if pystray is None:
            return
        try:
            self.tray = pystray.Icon("oled_screensaver", self._tray_image(), self._tray_hint(), self._tray_menu())
            self.tray.run_detached()
        except Exception:
            self.tray = None

    # the pill's kind already sums up what the app is doing, so the tray reads its state from there rather than
    # working it out a second way that could disagree: kind -> (how to draw the icon, which colour role to use)
    TRAY_BY_KIND = {"run": ("watch", "accent"), "black": ("black", "accent"), "paused": ("paused", "accent"),
                    "off": ("paused", "accent"), "error": ("problem", "bad")}

    def _tray_state(self):
        """Which of the four things the tray icon can be showing, from the same reading that colours the pill."""
        return self.TRAY_BY_KIND.get(getattr(self, "_chip_kind", "off"), ("watch", "accent"))[0]

    def _tray_image(self):
        """The tray icon in the current theme and the current state."""
        if Image is None:  # no Pillow: no tray icon at all, and nothing to draw
            return None
        state, role = self.TRAY_BY_KIND.get(getattr(self, "_chip_kind", "off"), ("watch", "accent"))
        return make_tray_image(tray_rgba(self.theme[role]), bool(self.theme["dark"]), state)

    def _tray_hint(self):
        """The one sentence the tray shows - as its tooltip and as the top line of its menu. Deliberately coarse (a
        word for the state, minutes of snooze, hours black today) instead of the live status line, because the icon
        is rebuilt whenever this changes and the status line changes every second.

        pystray builds its menu on its own thread, and Tk only answers on the main one, so this reads the plain
        strings the app keeps alongside the widgets - never a widget itself."""
        words = getattr(self, "_chip_text", "") or APP_NAME
        left = self._snooze_left()
        if left:
            words += f" - snoozed, about {left} min left"
        black = self.stats["days"].get(time.strftime("%Y-%m-%d"), {}).get("black", 0)
        if black:
            # counted in tens of minutes on purpose: the tray is rebuilt whenever this sentence changes, and
            # quoting the running total to the second would mean a new tray icon every second
            words += f" - {format_duration(black // 600 * 600)} black today"
        return words

    def _tray_menu(self):
        """The tray's right-click menu. Its words and ticks are callables, so a rebuild reads them afresh (see
        refresh_tray) and the menu says what the app really is doing, not what it was doing when the tray started."""
        put = self.tray_queue.put  # the tray runs in its own thread, so hand actions over via a queue
        snooze = pystray.Menu(
            pystray.MenuItem("15 minutes", lambda: put("snooze:15")),
            pystray.MenuItem("30 minutes", lambda: put("snooze:30")),
            pystray.MenuItem("1 hour", lambda: put("snooze:60")),
            pystray.MenuItem("2 hours", lambda: put("snooze:120")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("End snooze now", lambda: put("snooze:0"),
                             enabled=lambda _icon: self._snooze_left() > 0))
        return pystray.Menu(
            pystray.MenuItem(lambda _icon: self._tray_hint(), None, enabled=False),  # the state, in words
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Open", lambda: put("open"), default=True),
            pystray.MenuItem(lambda _icon: "Revert now" if self.is_black else "Test now", lambda: put("test")),
            pystray.MenuItem("Snooze", snooze),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Turn the screensaver on", lambda: put("toggle:enabled"),
                             checked=lambda _icon: bool(self.s["enabled"])),
            pystray.MenuItem("Make the taskbar background clear", lambda: put("toggle:clear"),
                             checked=lambda _icon: bool(self.s["taskbar_clear"])),
            pystray.MenuItem("Hide the taskbar (auto-hide)", lambda: put("toggle:taskbar"),
                             checked=lambda _icon: taskbar_hidden()),  # what Windows has, not what we last asked
            pystray.MenuItem("Black out every screen", lambda: put("toggle:all"),
                             checked=lambda _icon: bool(self.s["black_all_screens"])),
            pystray.Menu.SEPARATOR,
            # plain words only: this is built on the tray's thread, and it must not install anything from here
            pystray.MenuItem(lambda _icon: (f"Install {self._release['version']} - read what's new"
                                            if self._release else "Check for updates"),
                             lambda: put("updates"),
                             enabled=lambda _icon: not self._update_busy),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda: put("quit")))

    def refresh_tray(self, force=False):
        """Keep the tray in step with the app: the icon's shape and colour, its tooltip, and the menu's words and
        ticks. Only rebuilt when one of those actually changed - Windows notices every new icon you hand the tray,
        so this is not something to do once a second."""
        if not self.tray:
            return
        hint = self._tray_hint()
        # self.taskbar, not a fresh taskbar_hidden(): this runs every second and that call is a shell round trip.
        # The same tick re-reads Windows every three seconds and puts the answer in self.taskbar, so a change
        # Windows makes on its own still turns up here, three seconds late at worst.
        signature = (self._tray_state(), self.theme["accent"], bool(self.theme["dark"]), hint,
                     bool(self.s["enabled"]), bool(self.s["taskbar_clear"]), self.taskbar.get(),
                     bool(self.s["black_all_screens"]), bool(self.is_black),
                     self._release["version"] if self._release else "")
        if not force and signature == getattr(self, "_tray_seen", None):
            return
        self._tray_seen = signature
        try:
            self.tray.icon = self._tray_image()   # pystray redraws on assignment
            self.tray.title = hint[:127]          # Windows keeps at most 127 characters of tooltip
            self.tray.update_menu()               # and re-reads the callables above
        except Exception:
            log_error("redrawing the tray")

    def toggle_from_tray(self, which):
        """A tick chosen in the tray menu: change the same setting the window's own control changes, through the
        same handler, so there is no second copy of the rules for what any of them does."""
        if which == "enabled":
            self.enabled.set(not self.enabled.get())
            self.on_change()
        elif which == "all":
            self.all_var.set(not self.all_var.get())
            self.on_change()
        elif which == "clear":
            self.clear_var.set(not self.clear_var.get())
            self.on_clear_toggle()
        elif which == "taskbar":
            self.taskbar.set(not taskbar_hidden())  # on_taskbar re-reads Windows and corrects the tick either way
            self.on_taskbar()
        self.refresh_tray(force=True)

    def start_windows_watch(self):
        """Start listening for Windows locking, sleeping and rearranging the screens, and take the current state of
        the session as our starting point (this copy may have been started from a scheduled task while locked)."""
        try:
            self._locked = session_locked()
            watch_windows_events(self.sys_events.put)
            self._watching_events = True
        except Exception:
            self._watching_events = False
            log_error("watching for Windows events")

    def windows_event(self, name):
        """React to what Windows just did, straight away instead of on the next round of the timer."""
        self._events_seen[name] = self._events_seen.get(name, 0) + 1
        if name == "lock":
            self._locked = True
            if self._fade_win is not None:
                self.cancel_fade()  # the dimming overlay would sit on a desktop you cannot see
            if self.is_black:
                self.end_black()
                log("screen locked while the screen was black - the wallpaper was put back first")
        elif name in ("unlock", "resume"):
            self.after_wake("Windows woke this PC" if name == "resume" else "You unlocked the screen")
        elif name == "sleep":
            log("Windows is going to sleep")
        elif name == "displays":
            self._look_min = None    # a bar on a new screen measures differently
            self._tray_hwnd = None   # a bar that moved to another screen is a bar we never touched
            try:
                self.refresh_display_choices()
                self.refresh_black_options()
                self.refresh_display_info()
            except Exception:
                log_error("re-reading the screens after a screen change")
            log(f"screens changed - {len(list_monitors())} display(s) connected now")

    def after_wake(self, why):
        """Windows has rebuilt the desktop under us (wake or unlock): put the taskbar look back and re-measure,
        rather than letting the bar sit solid until the ten-second keep-alive happens to notice."""
        self._locked = False
        if self._fade_win is not None:
            self.cancel_fade()
        if self.is_black:
            self.end_black()  # the desktop is being shown again, so whatever we put there should go back
        self._look_min = None
        self._last_accent = -1e9
        try:
            if self._clear_applied:
                set_taskbar_clear(True, self.s["taskbar_opacity"])
            if self._fade_applied:
                set_taskbar_fade(True, self.s["taskbar_fade_level"])
        except Exception:
            pass
        self._last_clear = time.monotonic()
        if self._clear_applied or self._fade_applied:
            log(f"{why} - the taskbar effect was re-applied and the see-through reading started again")

    def hide_window(self):
        if self.tray:
            self.root.withdraw()
        else:
            self.root.iconify()

    def show_window(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def edit_programs(self):
        t = self.theme
        win = tk.Toplevel(self.root)
        win.title("Programs that pause the screensaver")
        win.geometry("420x360")
        win.configure(bg=t["bg"])
        ttk.Label(win, wraplength=390,
                  text="One program per line, for example mygame.exe. While any of them is running the "
                       "screensaver stays off. Games in Steam, Epic, GOG and Xbox folders are already "
                       "detected.").pack(anchor="w", padx=14, pady=(14, 6))
        txt = tk.Text(win, height=10, font=("Consolas", max(7, round(10 * self.scale))), bg=t["field"], fg=t["fg"],
                      insertbackground=t["fg"], relief="flat", highlightthickness=1, highlightbackground=t["stroke"],
                      padx=8, pady=6)
        txt.pack(fill="both", expand=True, padx=14)
        txt.insert("1.0", "\n".join(self.s["extra_programs"]))
        txt.focus_set()
        set_titlebar_dark(win, self.theme["dark"])

        def save():
            self.s["extra_programs"] = [line.strip().lower() for line in txt.get("1.0", "end").splitlines()
                                        if line.strip()]
            save_settings(self.s)
            self._scan_time = 0.0  # rescan right away
            win.destroy()
            self.toast("Saved")

        row = tk.Frame(win, bg=t["bg"])
        row.pack(fill="x", padx=14, pady=10)
        self.button(row, "Cancel", win.destroy).pack(side="right")
        self.button(row, "Save", save, primary=True).pack(side="right", padx=8)
        win.bind("<Escape>", lambda e: win.destroy())
        win.bind("<Control-Return>", lambda e: save())

    def pause_reason(self):
        """Why the screensaver should stay off right now (game / video), or None."""
        if fullscreen_app_active():
            return "fullscreen app"
        media = foreground_media()
        if media:
            return media
        if self.s["media_pause"]:
            player = media_app_running()
            if player:
                return f"media app ({player})"
        now = time.monotonic()
        if now - self._scan_time > 5:  # scanning every process is cheap, but not every second
            self._scan_time = now
            self._game = game_running(set(self.s["extra_programs"]))
        if self._game:
            return f"game ({self._game})"
        if self.s["call_pause"]:
            if now - self._cap_time > 5:
                self._cap_time = now
                self._cap_app = capture_in_use()
            if self._cap_app:
                return f"call ({self._cap_app})"
        return None

    def tick(self):
        try:
            idle = away_seconds()  # mouse, keyboard - and a gamepad in use, which Windows' clock does not see
            now = time.monotonic()
            self.record_time(now)
            if QUIT_FLAG.exists():  # the installer / uninstaller asks this copy to close
                remove_flag(QUIT_FLAG)
                self.quit()
                return
            if SHOW_FLAG.exists():  # the user started a second copy - show this window instead
                remove_flag(SHOW_FLAG)
                self.show_window()
            self.poll_background()
            while not self.sys_events.empty():  # what Windows just did to this session
                self.windows_event(self.sys_events.get_nowait())
            if time.monotonic() - self._last_lock_check > 10:  # double-check, in case a notice was ever missed
                self._last_lock_check = time.monotonic()
                locked = session_locked()
                if locked != self._locked:
                    self.windows_event("lock" if locked else "unlock")
            while not self.tray_queue.empty():  # actions chosen from the tray icon menu
                cmd = self.tray_queue.get_nowait()
                if cmd == "open":
                    self.show_window()
                elif cmd == "snooze":
                    self.toggle_snooze()
                elif cmd.startswith("snooze:"):
                    self.set_snooze(int(cmd.split(":", 1)[1]))  # "snooze:30" from the tray's submenu
                elif cmd.startswith("toggle:"):
                    self.toggle_from_tray(cmd.split(":", 1)[1])
                elif cmd == "updates":
                    self.show_window()
                    if self._release:
                        self.show_whats_new()
                    else:
                        self.check_updates(manual=True)
                elif cmd == "test":
                    self.test_now()
                elif cmd == "quit":
                    self.quit()
                    return
            if not self.is_black and now - self._last_sample >= 2:
                self._last_sample = now
                self.sample_wallpaper()
            if now - self._last_tb >= 3 and not self.taskbar_forced:
                self._last_tb = now
                actual = taskbar_hidden()
                if actual != self.taskbar.get():
                    self.taskbar.set(actual)
            if (self._clear_applied or self._fade_applied) and now - self._last_clear >= 10:
                self._last_clear = now  # Windows re-asserts its look now and then, so re-apply
                self.reapply_taskbar_effects()
            allowed, limit = self.schedule_info()
            reason = self.pause_reason() if (self.s["auto_pause"] and not self.is_black) else None
            self._busy = bool(reason)
            snoozed = self.snooze_until > now
            self.set_text(self.snooze_btn, "Resume" if snoozed else "Snooze 1h")
            if self._fade_win is not None and (not self.enabled.get() or snoozed or reason or not allowed):
                self.cancel_fade()  # something changed while dimming - stop and bring the screen back
            if not self.we_dir:
                self.resolve_we()  # keep looking, in case Wallpaper Engine shows up later
            if self.active_driver() == "engine" and not self.we_dir:
                self.set_status("Wallpaper Engine not found - use Browse.")
            elif not self.enabled.get():
                self.set_status("Disabled.")
            elif self.is_black:
                if self.test_end:  # 'Test now' run: revert on a timer, ignoring input
                    left = self.test_end - time.monotonic()
                    self.set_status(f"Test: reverting in {max(0, int(left) + 1)}s (or press Revert now).")
                    if left <= 0:
                        self.end_black()
                else:
                    if self.display_is_off:
                        self.set_status("Display is off - move the mouse to wake it.")
                    else:
                        self.set_status("Screen is black - move the mouse to restore.")
                    if (self.s["sleep_enabled"] and not self.display_is_off
                            and time.monotonic() - self.black_since >= self.s["sleep_minutes"] * 60):
                        display_off()
                        self.display_is_off = True
                    if idle < WAKE_THRESHOLD:
                        self.end_black()
            elif self._locked:
                self.set_status("Screen is locked - nothing to protect yet.")
            elif snoozed:
                self.set_status(f"Snoozed - back in {int((self.snooze_until - now) / 60) + 1} min.")
            elif not allowed:
                self.set_status("Outside your schedule - the screensaver is off for now.")
            elif reason:
                self.set_status(f"Paused - {reason} detected.")
            elif self._fade_win is not None:
                self.set_status("Fading to black...")
            else:
                self.set_status(f"Idle {int(idle)}s / {limit}s")
                if idle >= limit:
                    if self.s["fade_enabled"]:
                        self.start_fade()
                    elif self.go_black():
                        self.is_black = True
                    else:
                        self.set_status("Couldn't read the current wallpaper - see Details.")
        except Exception as e:  # keep the loop alive no matter what
            self.set_status(f"Error: {e}")
            log_error("main loop")
        self.root.after(1000, self.tick)

    def quit(self):
        if self.is_black:
            self.end_black()
        self.show_extras()
        for active, undo in ((self._clear_applied, set_taskbar_clear), (self._fade_applied, set_taskbar_fade)):
            if active:
                try:
                    undo(False)
                except Exception:
                    pass
        self.save_window_size()
        self.save_stats()
        self.cancel_fade()
        self._stop.set()
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
        self.root.destroy()


def run_installer_action(flag):
    """--install / --uninstall: runs without the normal window and reports through message boxes."""
    root = tk.Tk()
    root.withdraw()
    set_window_icon(root)
    try:
        if flag == "--install":
            done, info = install_app()
            if done:
                start_menu = ("You'll find it in your Start menu, and in Settings > Apps if you ever want to "
                              "remove it." if START_MENU_LINK.exists() else
                              "It is listed in Settings > Apps if you ever want to remove it, but no Start menu "
                              "entry could be made on this PC - the log in the app says why.")
                messagebox.showinfo(APP_NAME, f"{APP_NAME} was installed.\n\n{info}\n\n{start_menu}")
                subprocess.Popen([info])  # start the installed copy
            else:
                messagebox.showerror(APP_NAME, info)
        elif messagebox.askyesno(APP_NAME, f"Remove {APP_NAME} from this PC?"):
            delete = messagebox.askyesno(APP_NAME, "Also delete your saved settings, statistics and log?")
            uninstall_app(delete_settings=delete)
            messagebox.showinfo(APP_NAME, f"{APP_NAME} was removed.")
    except Exception as e:
        log_error(flag)
        messagebox.showerror(APP_NAME, f"Something went wrong:\n{e}")
    finally:
        root.destroy()


def main():
    args = sys.argv[1:]
    for flag in ("--install", "--uninstall"):
        if flag in args:
            run_installer_action(flag)
            return
    if not acquire_single_instance():  # already running: ask that copy to show its window, then stop
        if "--minimized" not in args:
            try:
                SHOW_FLAG.write_text("show", encoding="utf-8")
            except OSError:
                pass
        return
    root = tk.Tk()
    set_window_icon(root)
    App(root, "--minimized" in args)
    root.mainloop()


if __name__ == "__main__":
    main()

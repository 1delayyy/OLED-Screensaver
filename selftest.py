"""Check the interface and the background machinery still work, without touching your settings or your wallpaper.

    python selftest.py          # every tab, every theme, two text sizes, pictures in your temp folder
    python selftest.py --quick  # the same checks, no pictures

It runs from a throw-away copy of the program in your temp folder, so the settings file, statistics and log it
writes are not the ones you use, and it starts with the screensaver switched off: nothing here can black your
screen. Every door into Windows is shut before the window is built - registering at logon, changing the taskbar
(its look, and whether it hides), hiding your icons, switching Windows' own screensaver off - because those reach
into Windows itself and a test has no business doing that. It does ask Wallpaper Engine read-only questions (that is
the health check working), and it may create the black wallpaper project in your Wallpaper Engine folder, which the
program does on a normal start anyway.

Exit code is 0 when everything passed and 1 when something did not, so it can be run before a build.
"""
import ctypes
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
import urllib.request
import zipfile
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("TEMP", str(Path.home()))) / "OLED Screensaver selftest"
SHOTS = WORK / "pictures"
EVENTS = ("lock", "unlock", "sleep", "resume", "displays")
TABS = ("Screensaver", "Taskbar & looks", "Screens", "Stats", "App")
FAILURES = []


def check(label, ok, detail=""):
    """Report one result as it happens, and remember it for the exit code."""
    print(f"  [{'ok' if ok else 'XX'}] {label}{': ' + detail if detail else ''}")
    if not ok:
        FAILURES.append(label)
    return ok


def contrast(one, two):
    """The WCAG contrast ratio of two #rrggbb colours: 4.5 is where ordinary text is generally called readable,
    3.0 where large text is. Measured rather than eyeballed, so a palette cannot quietly be unreadable."""
    def luminance(colour):
        number = int(colour.lstrip("#"), 16)
        channels = []
        for shift in (16, 8, 0):
            value = ((number >> shift) & 0xFF) / 255.0
            channels.append(value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4)
        return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

    high, low = max(luminance(one), luminance(two)), min(luminance(one), luminance(two))
    return (high + 0.05) / (low + 0.05)


# ---------- taking a picture of our own window ----------
user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32


class InfoHeader(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", ctypes.c_long),
                ("biYPelsPerMeter", ctypes.c_long), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


def own_window():
    """This process's window, found by process id, so a copy of the app you have running is never photographed."""
    pid = wintypes.DWORD()
    wanted = ctypes.windll.kernel32.GetCurrentProcessId()
    found = []

    def each(hwnd, _lparam):
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == wanted and user32.IsWindowVisible(hwnd) and not user32.GetWindowLongW(hwnd, -8) & 0x0100:
            found.append(hwnd)
        return True

    keep = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, ctypes.c_ssize_t)(each)
    user32.EnumWindows(keep, 0)
    if not found:
        return None
    # the biggest window, not the topmost: a 'Saved' toast is on top for a second and would otherwise be
    # the thing in the photograph
    def area(hwnd):
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        return (rect.right - rect.left) * (rect.bottom - rect.top)

    return max(found, key=area)


def shoot(name):
    """PrintWindow asks the window to draw itself, so it works even when another window is on top of it."""
    hwnd = own_window()
    if not hwnd:
        return False
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width < 20 or height < 20:
        return False
    hdc = user32.GetWindowDC(hwnd)
    memory = gdi32.CreateCompatibleDC(hdc)
    bitmap = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = gdi32.SelectObject(memory, bitmap)
    drawn = bool(user32.PrintWindow(hwnd, memory, 2))  # 2 = let modern windows draw themselves
    gdi32.SelectObject(memory, old)
    header = InfoHeader()
    header.biSize, header.biWidth, header.biHeight = ctypes.sizeof(InfoHeader), width, -height
    header.biPlanes, header.biBitCount, header.biCompression = 1, 32, 0
    pixels = ctypes.create_string_buffer(width * height * 4)
    saved = False
    if drawn and gdi32.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(header), 0):
        SHOTS.mkdir(parents=True, exist_ok=True)
        from PIL import Image  # only needed for pictures, and it comes with the tray icon package

        Image.frombuffer("RGB", (width, height), pixels.raw, "raw", "BGRX", 0, 1).save(SHOTS / name)
        saved = True
    gdi32.DeleteObject(bitmap)
    gdi32.DeleteDC(memory)
    user32.ReleaseDC(hwnd, hdc)
    return saved


# ---------- the run itself ----------
def prepare():
    """A copy of the program in a temp folder, with its doors into Windows closed, and settings nobody uses."""
    if not (HERE / "idle_black_app.py").exists():
        sys.exit(f"selftest.py has to sit next to idle_black_app.py (looked in {HERE})")
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    for name in ("idle_black_app.py", "oled.ico"):
        if (HERE / name).exists():
            shutil.copy2(HERE / name, WORK / name)
    spec = importlib.util.spec_from_file_location("oled_selftest", WORK / "idle_black_app.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["oled_selftest"] = module
    spec.loader.exec_module(module)
    module.set_startup = lambda *a, **k: None      # must not touch whether the program starts at logon
    module.set_taskbar_clear = lambda *a, **k: None  # must not change your taskbar
    module.set_taskbar_fade = lambda *a, **k: None
    module.set_desktop_icons = lambda *a, **k: None  # must not hide your desktop icons
    module.set_windows_screensaver = lambda *a, **k: None  # must not touch your Windows screensaver setting
    module.set_taskbar_hidden = lambda *a, **k: None  # must not switch your taskbar's auto-hide for real
    module.launch_translucenttb = lambda *a, **k: False  # must not start TranslucentTB on your PC
    module.install_translucenttb = lambda *a, **k: (False, "self-test: nothing is installed by a test")
    settings = dict(module.DEFAULTS)
    settings.update({"enabled": False, "update_check": False, "sleep_enabled": False, "ui_scale": 100})
    (WORK / "settings.json").write_text(json.dumps(settings), encoding="utf-8")  # load_settings keeps the copy
    return module


def widgets_in_page(app):
    """How many widgets the page you are looking at holds. The real bug this catches is a tab that builds itself
    empty: the tab is there, its widgets went into the wrong frame, and you see a blank page."""
    canvas = app._tab_canvas.get(app.tabs.select())
    if canvas is None:
        return -1

    def count(widget):
        children = widget.winfo_children()
        return len(children) + sum(count(child) for child in children)

    return count(canvas)


def button_words(widget):
    """The text of every button inside a widget, found by walking its children. Used to check that a page offers
    what it should - without pressing anything, because some of those buttons would put a window on your screen."""
    found = []
    for child in widget.winfo_children():
        if child.winfo_class() == "TButton":
            found.append(str(child.cget("text")))
        found += button_words(child)
    return found


def layout_checks(app, root):
    """Measure the page that is showing right now: does any card want more width than its column gives it, does
    any heading have to wrap, and does any table lose a column to wrapping? All three mean the columns are too
    tight, and none of them shows up in a screenshot until you look hard for it. Heights are compared against the
    same words in the same font with wrapping turned off, so this asks Tk rather than doing sums.
    Returns (wrapped_headings, too_wide_cards, folded_tables)."""
    control = tk.Label(root, text="")
    root.update_idletasks()
    wrapped, too_wide, folded = [], [], []

    def alive(*widgets):
        """A card or a label that has since been thrown away. The app rebuilds a few of them - the restore picker,
        the wallpaper list - and the lists this measures keep the old entries, which report nothing."""
        try:
            return all(widget.winfo_exists() for widget in widgets)
        except tk.TclError:
            return False

    for box, heading in app._cards:
        column = box.master
        if not alive(box, heading, column) or column.winfo_width() <= 4:
            continue  # gone, or a page that is not showing and so has no real widths to compare against
        if box.winfo_reqwidth() > column.winfo_width() + 2:
            too_wide.append(f"{str(heading.cget('text')) if heading else 'an untitled card'} wants "
                            f"{box.winfo_reqwidth()}px, the column gives {column.winfo_width()}px")
        if heading is not None:
            control.configure(text=heading.cget("text"), font=heading.cget("font"), wraplength=0)
            root.update_idletasks()
            if heading.winfo_reqheight() > control.winfo_reqheight() + 2:
                wrapped.append(str(heading.cget("text")))
    for widget, _frame, _wide, _inset in app._wraps:  # a label holding a table lines its columns up with spaces
        if not alive(widget):
            continue
        text = str(widget.cget("text"))
        if "\n" not in text or not widget.winfo_ismapped():
            continue
        control.configure(text=text, font=widget.cget("font"), wraplength=0)
        root.update_idletasks()
        if widget.winfo_reqheight() > control.winfo_reqheight() + 2:
            folded.append(f"{text.splitlines()[0]!r} and its {text.count(chr(10)) + 1} rows")
    control.destroy()
    return wrapped, too_wide, folded


def ttb_doors(module):
    """The TranslucentTB hand-off: finding the package, reading its settings file the way TranslucentTB reads
    it (comments, trailing commas, and a file that must never be written over when it cannot be parsed), and
    writing the clear look without disturbing the rest of the file. All of it happens in a temp folder shaped
    like the package one, so nothing on the real PC is touched."""
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "Packages"
        settings = base / "28017CharlesMilette.TranslucentTB_v826wp6bftszj" / "RoamingState" / "settings.json"
        empty = module.find_translucenttb(packages_dir=base)
        check("an empty Packages folder means TranslucentTB is not installed",
              not empty["installed"] and not empty["aumid"] and empty["settings_path"] is None)
        ok, why = module.set_ttb_desktop_clear(packages_dir=base)
        check("writing the clear look on a PC without TranslucentTB says so, and writes nothing",
              not ok and "not installed" in why and not settings.exists())

        settings.parent.mkdir(parents=True)
        found = module.find_translucenttb(packages_dir=base)
        check("the package folder is found, with its settings file and Start-menu id",
              found["installed"] and found["settings_path"] == str(settings)
              and found["aumid"].endswith("!TranslucentTB"), found.get("aumid") or "-")

        settings.write_text('{"verbosity": "warn", "desktop_appearance": {"accent": "normal"},\n'
                            '  "maximized_window_appearance": {"enabled": true}}  // a comment\n',
                            encoding="utf-8")
        ok, _msg = module.set_ttb_desktop_clear(packages_dir=base)
        data = json.loads(settings.read_text(encoding="utf-8"))
        check("the clear look lands in a real settings file - comments and all - keeping every other setting",
              ok and data["desktop_appearance"]["accent"] == "clear"
              and data["desktop_appearance"]["color"] == "#00000000"
              and data["verbosity"] == "warn" and data["maximized_window_appearance"]["enabled"] is True)
        check("the accent read back from the file is the one written",
              module.ttb_desktop_accent(packages_dir=base) == "clear")

        settings.write_text('{"a": 1', encoding="utf-8")
        before = settings.read_text(encoding="utf-8")
        ok, why = module.set_ttb_desktop_clear(packages_dir=base)
        check("a settings file that cannot be parsed is refused, and left exactly as it was",
              not ok and "could not be parsed" in why and settings.read_text(encoding="utf-8") == before)

        settings.unlink()
        ok, _msg = module.set_ttb_desktop_clear(packages_dir=base)
        data = json.loads(settings.read_text(encoding="utf-8"))
        check("a missing settings file is created with the clear look, ready for TranslucentTB's first run",
              ok and data["desktop_appearance"]["accent"] == "clear")

        value, err = module.read_json_leniently('{"u": "https://x", "b": [1, 2,],} /* c */ // d\n')
        check("comments, trailing commas and URLs inside strings are read the way TranslucentTB reads them",
              err is None and value == {"u": "https://x", "b": [1, 2]}, str(err) or "-")
        value, err = module.read_json_leniently('{"a": "unterminated')
        check("a broken file is reported as broken, not guessed at", value is None and bool(err))

    check("the XAML taskbar is told from the Windows build: 22000 and up yes, Windows 10 no",
          module.taskbar_is_xaml("26300.10075") and module.taskbar_is_xaml("22621.1")
          and not module.taskbar_is_xaml("19045.2155") and not module.taskbar_is_xaml("unknown"))

    cmd = module.ttb_winget_command()
    check("the winget command installs TranslucentTB by its own package id, asking nothing mid-way",
          cmd[:4] == ["winget", "install", "-e", "--id"] and module.TTB_WINGET_ID in cmd
          and "--accept-package-agreements" in cmd and "--accept-source-agreements" in cmd, " ".join(cmd))
    check("winget availability is answered as a plain yes or no, and the installer is never run by a test",
          isinstance(module.winget_available(), bool))


def update_checks(app, module, root):
    """The updater, with nothing real about it: no GitHub, no download, no script run, none of your settings.

    The version numbers are fake on purpose. What these doors test is what the app does with an answer from GitHub,
    and more importantly what it refuses to do without one."""
    def blocked_upload(*_args, **_kwargs):
        raise AssertionError("a test tried to reach the internet")

    urllib.request.urlopen = blocked_upload  # nothing in this file has any business asking the internet

    read_latest = module.github_latest  # the reading of GitHub's reply, kept for the one door that tests it

    release = {"version": "9.9.9", "notes": "### Added\r\n\r\n- A door that opens when you ask it.\r\n",
               "date": "2026-12-05", "page": "https://example.invalid/release",
               "file": {"name": "OLED-Screensaver-9.9.9-windows-x64.zip", "url": "https://example.invalid/f.zip",
                        "size": 20971520, "sha256": "ab" * 32}}
    kept = {key: app.s.get(key) for key in ("update_check", "update_seen", "update_skipped", "update_last",
                                            "update_pending")}
    asked, said, downloaded = [], [], []
    errors = module.ERROR_COUNT  # the refusals below are errors on purpose, and the log keeps them
    settings_file = module.SETTINGS_FILE  # the app's own file, which for a test run is in the temp folder
    written = settings_file.read_text(encoding="utf-8")  # the doors below save settings for real, into this file

    def fake_latest(*_args, **_kwargs):
        asked.append("ask")
        return json.loads(json.dumps(release))  # a copy: nothing can quietly change the test's own words

    def no_download(*_args, **_kwargs):
        downloaded.append("download")
        raise AssertionError("a test tried to download something")

    module.github_latest = fake_latest  # from here on, 'asking GitHub' means asking this function
    app.notify_update = lambda found: said.append(found["version"])
    real_download, module.download_file = module.download_file, no_download
    real_whats_new = app.show_whats_new

    def pump(seconds=4.0):
        """Answer after the window has been given a chance to stay alive: the asking happens in a thread, and the
        answer is only read by the main loop, which is exactly the thing worth testing."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            root.update()
            app.poll_background()
            if not app._update_result and not app._update_busy:
                return True
            time.sleep(0.01)
        return False

    def card_lines():
        return f"{app.update_note.cget('text')} | {app.update_detail.cget('text')}"

    try:
        app.s.update({"update_check": True, "update_seen": "", "update_skipped": "", "update_last": 0,
                      "update_pending": None})
        app._release, app._update_error, app._update_busy, app._update_done = None, "", "", ""
        app.refresh_update_card()
        check("the card says what is true before anything has been asked", "newest version" in card_lines().lower()
              or "not asked" in card_lines().lower(), card_lines())

        busy = []
        real_ask = app._update_worker

        def slow_worker(manual):  # hold the answer back long enough to see whether the window is waiting
            time.sleep(0.35)
            real_ask(manual)

        app._update_worker = slow_worker
        app.check_updates(manual=True)
        busy.append(app._update_busy)
        check("pressing Check now does not sit there waiting for the internet", bool(busy[0]) and root.winfo_exists(),
              busy[0])
        check("and the card says which step it is on while it asks", "GitHub" in app.update_note.cget("text"),
              app.update_note.cget("text"))
        ok_pump = pump()
        app._update_worker = real_ask
        check("the answer arrives through the main loop, not from the thread", ok_pump and asked == ["ask"],
              f"asked {asked}")
        check("a newer version is said on the card, with the size and the file",
              "9.9.9" in app.update_note.cget("text") and "20.0 MB" in app.update_detail.cget("text")
              and "windows-x64" in app.update_detail.cget("text"), card_lines())
        check("the day it asked is kept, so it does not ask again for a day", int(app.s["update_last"] or 0) > 0)
        on_disk = json.loads(settings_file.read_text(encoding="utf-8"))
        check("and that day is written down, so restarting the app does not mean asking GitHub again",
              int(on_disk.get("update_last") or 0) > 0, f"the file says {on_disk.get('update_last')!r}")
        check("nothing is downloaded by looking", not downloaded, str(downloaded))

        app.s["update_seen"] = ""
        app._release = None
        app.check_updates(manual=False)
        pump()
        check("a version it has not mentioned is mentioned out loud", said == ["9.9.9"], str(said))
        app._release = None
        app.check_updates(manual=False)
        pump()
        check("the same version is not mentioned twice", said == ["9.9.9"], str(said))

        tray, app.tray = app.tray, None  # a PC with no tray icon: the window is the only way of saying anything
        app._release = json.loads(json.dumps(release))
        app.s["update_seen"] = ""
        said.clear()
        tops_before = len([w for w in root.winfo_children() if w.winfo_class() == "Toplevel"])
        app.update_found(app._release, manual=False)
        root.update()
        opened = len([w for w in root.winfo_children() if w.winfo_class() == "Toplevel"]) - tops_before
        for extra in [w for w in root.winfo_children() if w.winfo_class() == "Toplevel"]:
            extra.destroy()
        app.tray = tray
        check("without a tray icon to notify anybody, it says so in a window instead",
              opened == 1 and not said, f"{opened} window(s), {said}")

        check("installing is refused where there is no program folder to replace, and says why",
              app.install_btn.instate(["disabled"]) and "source" in app.update_detail.cget("text"),
              app.update_detail.cget("text"))
        release["file"]["sha256"] = ""  # GitHub published the file without a digest
        app._release = json.loads(json.dumps(release))
        app.refresh_update_card()
        check("a file with no checksum to check it against is never installed",
              "checksum" in app.install_block() and app.install_btn.instate(["disabled"]), app.install_block())
        release["file"]["sha256"] = "ab" * 32

        app._release = json.loads(json.dumps(release))
        app.show_whats_new()  # the real window, so the buttons it offers are the ones a person gets
        root.update()
        tops = [w for w in root.winfo_children() if w.winfo_class() == "Toplevel"]

        def inside(widget, class_name):
            found = [child for child in widget.winfo_children() if child.winfo_class() == class_name]
            for child in widget.winfo_children():
                found += inside(child, class_name)
            return found

        # the notes window, found by its name and not by the stack: a 'Saved' toast - topmost, and alive for
        # nearly two seconds after the last settings change - can sit above any window, and which one that is
        # is a matter of timing, not of what this door is testing
        new_win = next((w for w in tops if "What's new" in w.title()), None)
        words = "".join(box.get("1.0", "end") for box in inside(new_win, "Text")) if new_win else ""
        pressed = [str(b.cget("text")) for b in inside(new_win, "TButton")] if new_win else []
        title = new_win.title() if new_win else ""
        check("What's new shows the notes written for that release, not just a number",
              bool(new_win) and "A door that opens" in words and "9.9.9" in title, f"{title}: {words[:60]!r}")
        check("and it offers to leave this alone as well as to install",
              "Skip this version" in pressed and "Not now" in pressed and "Download and install" not in pressed,
              ", ".join(pressed))
        next(b for b in inside(new_win, "TButton") if str(b.cget("text")) == "Skip this version").invoke()
        root.update()
        check("'Skip this version' is kept, and silences the card",
              app.s["update_skipped"] == "9.9.9" and app._release is None and not new_win.winfo_exists(),
              str(app.s["update_skipped"]))
        said.clear()
        app._release = None
        app.check_updates(manual=False)
        pump()
        check("a version you asked not to be told about is not offered again",
              app._release is None and not said, f"release={bool(app._release)}, said={said}")

        # the handover script: it runs once the app is gone, so its one job is to lose nothing
        script = module.handover_script(Path("C:/x/_update.bat"), r"C:\x\OLED Screensaver", r"C:\x\_update_program",
                                        r"C:\x\_update_old", "OLED Screensaver.exe", 4321, Path("C:/x/log.txt"))
        deletes = re.findall(r"(?:rd|del) /s? ?/q \"([^\"]+)\"", script)
        check("the script that finishes an update deletes nothing but the old files and itself",
              set(deletes) <= {"%OLD%", "%~f0"}, ", ".join(sorted(set(deletes))))
        check("the script waits until this app has really closed before it touches the folder",
              "tasklist" in script and script.index("tasklist") < script.index("move /y"))
        check("the swap is moves, not copies, so the program is never half-installed",
              script.count("move /y") == 3, f"{script.count('move /y')} moves")
        check("the old version comes back if the new files will not move in",
              "the old ones back" in script and script.index("the old ones back") < script.index(":restored"),
              script.splitlines()[17] if len(script.splitlines()) > 17 else "")
        check("the script writes what it did somewhere the app cannot be blamed for",
              'set "LOG=' in script and script.count("%LOG%") >= 6, f"{script.count('%LOG%')} mentions of the log")

        # and the script is then run for real, in a folder of its own, with the one line that would start the
        # program commented out: a swap that does not happen is the bug worth catching here
        swap = WORK / "swap"
        shutil.rmtree(swap, ignore_errors=True)
        (swap / "program").mkdir(parents=True)
        (swap / "program" / "old-file.txt").write_text("the version you had", encoding="utf-8")
        (swap / "_update_program").mkdir()
        (swap / "_update_program" / "new-file.txt").write_text("the version you are getting", encoding="utf-8")
        gone = subprocess.Popen([sys.executable, "-c", "pass"])  # a process id that will certainly be finished
        gone.wait()
        log_path = swap / "update-log.txt"
        text = module.handover_script(swap / "_update.bat", swap / "program", swap / "_update_program",
                                      swap / "_update_old", "OLED Screensaver.exe", gone.pid, log_path)
        (swap / "_update.bat").write_text(text.replace('start ""', 'rem start ""'), encoding="utf-8", newline="\r\n")
        ran = subprocess.run(["cmd", "/c", str(swap / "_update.bat")], timeout=90,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        check("the handover script really moves the new files into the program's folder",
              (swap / "program" / "new-file.txt").exists() and not (swap / "program" / "old-file.txt").exists()
              and not (swap / "_update_program").exists() and not (swap / "_update.bat").exists()
              and "done" in (log_path.read_text(encoding="utf-8") if log_path.exists() else ""),
              f"exit {ran.returncode} (a script that deletes itself leaves cmd with nothing to report, so the log "
              f"is the proof), last line {log_path.read_text(encoding='utf-8').splitlines()[-1]!r}"
              if log_path.exists() else "no log at all")

        shutil.rmtree(swap, ignore_errors=True)  # now the same thing with nothing to move in
        (swap / "program").mkdir(parents=True)
        (swap / "program" / "old-file.txt").write_text("the version you had", encoding="utf-8")
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        gone.wait()
        (swap / "_update.bat").write_text(text.replace('start ""', 'rem start ""'), encoding="utf-8", newline="\r\n")
        failed = subprocess.run(["cmd", "/c", str(swap / "_update.bat")], timeout=90,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        check("and when the new files will not move in, the old ones are still there afterwards",
              failed.returncode == 1 and (swap / "program" / "old-file.txt").exists()
              and (swap / "_update.bat").exists()  # left behind on purpose: a failure needs something to read
              and "the old ones back" in (log_path.read_text(encoding="utf-8") if log_path.exists() else ""),
              f"exit {failed.returncode}, "
              + (str(log_path.read_text(encoding="utf-8").splitlines()[-1]) if log_path.exists() else "no log"))

        # the worker that does the downloading, with a fake program folder of its own: the point is to watch it
        # refuse, and to watch what it leaves behind when it agrees
        fake = WORK / "installed"
        shutil.rmtree(fake, ignore_errors=True)
        (fake / "OLED Screensaver").mkdir(parents=True)
        exe_name = Path(sys.executable).name
        (fake / "OLED Screensaver" / exe_name).write_text("the version you had", encoding="utf-8")
        zip_path = WORK / "honest.zip"
        with zipfile.ZipFile(zip_path, "w") as archive:  # a real zip, so its digest can be worked out for real
            archive.writestr(f"OLED Screensaver/{exe_name}", "the version you are getting")
        good_digest = module.sha256_of(zip_path)

        def wrong_bytes(url, dest, progress=None, **_kwargs):
            Path(dest).write_bytes(b"the wrong bytes for the digest that release claims")

        def right_bytes(url, dest, progress=None, **_kwargs):
            shutil.copyfile(zip_path, dest)

        real_target, real_popen, real_quit = module.update_target, subprocess.Popen, app.quit
        popped, quit_called = [], []
        try:
            module.update_target = lambda: (fake / "OLED Screensaver", "")
            subprocess.Popen = lambda *a, **k: popped.append(a)
            app.quit = lambda: quit_called.append("close")
            release["file"]["sha256"] = "cd" * 32  # a digest the download will not match
            module.download_file = wrong_bytes
            app._install_result = None
            app._install_worker(json.loads(json.dumps(release)))
            refused = str(app._install_result)
            check("a download whose SHA-256 is not the one published for that file is never installed",
                  "SHA-256" in refused and not popped and not (fake / "_update.bat").exists()
                  and (fake / "OLED Screensaver" / exe_name).exists(), refused)

            release["file"]["sha256"] = good_digest
            module.download_file = right_bytes
            app._install_result = None
            app._install_worker(json.loads(json.dumps(release)))
            settle(root)  # the app closes itself through a queued callback, so the queue has to run to see that it did
            check("a download that is the file it claims to be is checked, unpacked, handed over, and then the app "
                  "closes",
                  popped and quit_called and (fake / "_update_program" / exe_name).exists()
                  and (fake / "_update.bat").exists() and bool(app.s.get("update_pending")),
                  refused if app._install_result else f"{len(popped)} thing started")

            empty = WORK / "no-program.zip"  # a zip that is a valid zip and contains no program
            with zipfile.ZipFile(empty, "w") as archive:
                archive.writestr("OLED Screensaver/readme.txt", "nothing to run here")
            release["file"]["sha256"] = module.sha256_of(empty)
            module.download_file = lambda url, dest, progress=None, **_k: shutil.copyfile(empty, dest)
            app._install_result = None
            popped.clear()
            quit_called.clear()
            app._install_worker(json.loads(json.dumps(release)))
            check("and a zip with no program in it is refused before anything is handed over",
                  not popped and not quit_called and "is not the program" in str(app._install_result),
                  str(app._install_result))

            # a refusal is only worth having if it reaches the screen, and stops being said once it is stale
            app.s["update_pending"] = None  # the handover above is over - the next start would have believed it
            app.poll_background()  # the app's own way of turning that answer into words on the card
            note, detail = str(app.update_note.cget("text")), str(app.update_detail.cget("text"))
            check("a refused install is said on the card, with the reason it was refused",
                  "did not finish" in note and "is not the program" in detail, f"{note} | {detail}")
            app.check_updates(manual=True)
            pump()  # the asking and the answering go the whole way round, so nothing is left half-done below
            check("and asking again takes a stale failure off the card",
                  app._install_error == "" and "You have" in str(app.update_note.cget("text")),
                  str(app.update_note.cget("text")))
        finally:
            subprocess.Popen, module.update_target, app.quit = real_popen, real_target, real_quit

        # GitHub's reply, read off a canned one: the shape of it is not something to discover on someone's PC
        body = json.dumps({"tag_name": "v9.9.9", "name": "9.9.9", "body": "### Added\n\n- A door.",
                           "html_url": "https://example.invalid/release", "published_at": "2026-12-05T10:00:00Z",
                           "assets": [{"name": "OLED-Screensaver-9.9.9-source-code.zip", "size": 100,
                                       "browser_download_url": "https://example.invalid/source.zip"},
                                      {"name": "OLED-Screensaver-9.9.9-windows-x64.zip", "size": 20971520,
                                       "browser_download_url": "https://example.invalid/f.zip",
                                       "digest": "SHA256:" + "AB" * 32}]}).encode()

        class Reply:
            headers = {"Content-Length": str(len(body))}

            def read(self, _limit=0):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

        urllib.request.urlopen = lambda *a, **k: Reply()
        try:
            read = read_latest()  # the app's own reading of a reply, with only the internet replaced
        finally:
            urllib.request.urlopen = blocked_upload
        check("GitHub's reply is read as a version, its notes, its date and its Windows file",
              read["version"] == "9.9.9" and "A door." in read["notes"] and read["date"] == "2026-12-05"
              and read["file"]["name"].endswith("windows-x64.zip"), json.dumps(read["file"]))
        check("the checksum GitHub publishes for that file is picked up from the reply",
              read["file"]["sha256"] == "ab" * 32, read["file"]["sha256"][:16])
        check("the source zip is never the file chosen to install", "source" not in read["file"]["name"],
              read["file"]["name"])
        check("a release's markdown is written out as words to read, not symbols",
              module.release_notes("## Fixes\r\n\r\n- one\r\n* two\r\n<!-- hidden -->\r\n\r\n\r\n\r\n- three")
              .splitlines() == ["Fixes", "", "• one", "• two", "", "• three"],
              repr(module.release_notes("## Fixes\n\n- one")))

        # the end of a handover: believed only when the version that is running is the one that was promised
        app.s["update_pending"] = {"from": "1.0.0", "to": "9.9.9", "when": "2026-12-05 10:00"}
        app._update_done = ""
        app.finish_pending_update()
        check("an update that left the same version running is not called a success",
              "did not take" in app._update_done and app.s["update_pending"] is not None, app._update_done)
        app.s["update_pending"] = {"from": "1.0.0", "to": module.APP_VERSION, "when": "2026-12-05 10:00"}
        app._update_done = ""
        app.finish_pending_update()
        check("the version actually running is what ends the story",
              "this is that version" in app._update_done and app.s["update_pending"] is None, app._update_done)
    finally:
        app.s.update(kept)
        app._release, app._update_busy, app._update_error, app._update_done = None, "", "", ""
        app._install_result, app._install_error = None, ""
        module.ERROR_COUNT = errors  # the refusals above are errors on purpose, and the log keeps them
        for shadow in ("notify_update", "quit", "show_whats_new"):
            try:
                delattr(app, shadow)  # the app's own methods again, not the test's
            except AttributeError:
                pass
        module.download_file = real_download
        app.refresh_update_card()
        settings_file.write_text(written, encoding="utf-8")  # the file as it was before any of this
        urllib.request.urlopen = blocked_upload  # and still nothing to reach


def settle(root, rounds=3):
    """Let Tk finish laying out before measuring any of it. A page only learns its new width a moment after the
    window changes size, so measuring straight away finds the numbers from the size it used to have."""
    for _ in range(rounds):
        root.update()
        root.update_idletasks()


def main():
    quick = "--quick" in sys.argv
    module = prepare()
    print(f"{module.APP_NAME} {module.APP_VERSION} self-test (screensaver off, working folder {WORK})\n")
    check("the version is a number Windows and Settings can read",
          all(part.isdigit() for part in module.APP_VERSION.split(".")[:2]), module.APP_VERSION)

    root = tk.Tk()
    app = module.App(root, False)
    try:
        check("the app is listening for Windows events", app._watching_events)
        check("the lock reading is not stuck on locked", not app._locked, f"input desktop reads {module.session_desktop()!r}")
        wide, high = app.root.winfo_width(), app.root.winfo_height()
        check("the window opened at a usable size", wide > 380 and high > 380, f"{wide}x{high}")

        names = [app.tabs.tab(tab, "text") for tab in app.tabs.tabs()]
        check("every tab is there in the expected order", tuple(names) == TABS, ", ".join(names))
        check("the report is not somewhere you browse past", "Details" not in names, f"row is: {', '.join(names)}")
        wrapped, squeezed, folded = [], [], []
        for index, name in enumerate(names):
            app.tabs.select(index)
            app.on_tab_changed()
            settle(root)  # a page only has real widths to measure once the layout has caught up
            fold, tight, rows = layout_checks(app, root)  # only the page showing now has real widths to measure
            wrapped, squeezed, folded = wrapped + fold, squeezed + tight, folded + rows
            filled = widgets_in_page(app)
            shot = f"dark-{index + 1}-{'-'.join(name.lower().replace('&', '').split())}.png"
            if quick:
                check(f"the {name} tab has content", filled > 4, f"{filled} widgets")
            elif check(f"the {name} tab has content", filled > 4, f"{filled} widgets"):
                shoot(shot)

        print()
        # five tabs instead of nine is only a good idea if the settings all survived the move and are still split
        # sensibly, so count them rather than trusting the layout code
        counts = {}
        for page in ("Screensaver", "Taskbar & looks", "Screens"):
            inner = app._pages[page][1]
            frames, _counter = app._columns[str(inner)]
            counts[page] = tuple(len(col.winfo_children()) for col in frames)
        check("the first page's cards are split between two columns", counts["Screensaver"] == (3, 3),
              f"Screensaver {counts['Screensaver']}, Taskbar & looks {counts['Taskbar & looks']}, "
              f"Screens {counts['Screens']}")
        check("no card is alone down a column of its own",
              all(abs(a - b) <= 1 for a, b in counts.values()), str(counts))
        check("no card heading wraps onto a second line", not wrapped, ", ".join(wrapped[:3]))
        check("no card wants more width than the column it was given", not squeezed, ", ".join(squeezed[:3]))
        check("no table's columns get pushed onto a second line", not folded, ", ".join(folded[:3]))
        # a tall page must be scrollable by eye as well as by wheel: Tk's arrows decide a clam scrollbar's
        # thickness, and get that wrong and the bar is a one-pixel line nobody can find or press
        thin = []
        for index, name in enumerate(names):
            app.tabs.select(index)
            app.on_tab_changed()
            root.update()
            canvas = app._tab_canvas[app.tabs.select()]
            page = canvas.winfo_children()[0]
            for bar in (child for child in canvas.master.winfo_children() if child.winfo_class() == "TScrollbar"):
                if page.winfo_reqheight() > canvas.winfo_height() + 4 and bar.winfo_width() < 9:
                    thin.append(f"{name} ({bar.winfo_width()}px)")
        check("a page taller than the window gets a scrollbar you can see", not thin, ", ".join(thin))
        app.tabs.select(0)  # the Why? to be tested is on this page, and an unmapped page reports nothing mapped
        app.on_tab_changed()
        root.update()
        hidden, shown = app._whys[0]
        hidden.event_generate("<Button-1>")
        root.update()
        opened, text_open = shown.winfo_ismapped(), str(shown.cget("text"))
        hidden.event_generate("<Button-1>")
        root.update()
        check("a card's Why? opens its explanation and closes it again",
              bool(opened) and len(text_open) > 60 and not shown.winfo_ismapped(),
              f"{len(text_open)} characters, and it says {hidden.cget('text')!r} again after closing")
        check("every long explanation is behind a Why?, not printed on the card",
              len(app._whys) >= 4, f"{len(app._whys)} explanations tucked away")

        app.show_details()
        root.update()
        check("the report opens where the settings were, not in a pop-up",
              app.tabs.select() == str(app.details_tab) and len(str(app.details_text.get("1.0", "end"))) > 200,
              f"{len(app.tabs.tabs())} tabs in the row while it is open")
        app.tabs.select(0)
        app.on_tab_changed()
        root.update()
        check("picking a real tab puts the report away again", "Details" not in
              [app.tabs.tab(tab, "text") for tab in app.tabs.tabs()], f"{len(app.tabs.tabs())} tabs")
        app.show_details()
        root.update()
        check("and it opens again with the same widgets, not a fresh empty one",
              widgets_in_page(app) > 4, f"{widgets_in_page(app)} widgets")
        fold, tight, rows = layout_checks(app, root)
        wrapped, squeezed, folded = wrapped + fold, squeezed + tight, folded + rows
        app.tabs.select(0)
        app.on_tab_changed()
        root.update()
        roles = {tuple(sorted(theme)) for theme in module.THEMES.values()}
        check("every theme gives every colour the interface asks for", len(roles) == 1,
              f"{len(module.THEMES)} themes, {len(roles.pop())} colours each" if len(roles) == 1 else
              "the themes do not agree on their colour names")
        check("every theme is named and says whether it is a dark one",
              all(isinstance(theme.get("name"), str) and isinstance(theme.get("dark"), bool)
                  for theme in module.THEMES.values()))
        thin = [f"{key}/{role} on {face} {contrast(theme[role], theme[face]):.1f}"
                for key, theme in module.THEMES.items() for face in ("bg", "card", "field")
                for role in ("fg", "muted") if contrast(theme[role], theme[face]) < 4.5]
        check("words are readable on the window, in a card and in a text box in every theme", not thin,
              "; ".join(thin[:3]))
        thin = [f"{key}/button {contrast(theme['accent_fg'], theme['accent']):.1f}"
                for key, theme in module.THEMES.items() if contrast(theme["accent_fg"], theme["accent"]) < 4.5]
        check("the words on an accent-coloured button are readable in every theme", not thin, "; ".join(thin[:3]))
        thin = [f"{key}/accent {contrast(theme['accent'], theme['card']):.1f}"
                for key, theme in module.THEMES.items() if contrast(theme["accent"], theme["card"]) < 3.0]
        check("the colour for things you can act on stands out in every theme", not thin, "; ".join(thin[:3]))

        before = app.root.cget("bg")
        app.theme_var.set(app._theme_label("light"))
        app.on_theme()
        root.update()
        after = app.root.cget("bg")
        check("a theme picked from the list recolours the whole window", after != before, f"{before} -> {after}")
        check("the theme you pick is the one saved, and the dark answer follows it",
              app.s["theme"] == "light" and app.s["dark_mode"] is False, f"saved {app.s['theme']}")
        if not quick:
            app.tabs.select(0)
            app.on_tab_changed()
            root.update()
            shoot("light-1-screensaver.png")
            app.tabs.select(TABS.index("Taskbar & looks"))  # the pick list, in every theme, so they can be compared
            for key in module.THEME_ORDER:
                app.theme_var.set(app._theme_label(key))
                app.apply_theme()
                root.update()
                shoot(f"theme-{key}.png")
            app.tabs.select(0)
        app.theme_var.set(app._theme_label("dark"))
        app.on_theme()
        root.update()

        # 'Apply recommended settings' and 'Reset to defaults' both push settings back onto the window: the theme
        # pick list is one of the widgets they have to fill in, so a name that is not in the list would show up here
        app.s.update({"minutes": 4, "theme": "matcha"})
        app.push_settings_to_ui()
        root.update()
        check("settings pushed back onto the window reach the theme list and the slider",
              app.theme_var.get() == app._theme_label("matcha") and int(app.slider.get()) == 4,
              f"{app.theme_var.get()}, {int(app.slider.get())} minutes")
        app.s["theme"] = "dark"
        app.push_settings_to_ui()
        root.update()

        # 1.7.0 replaced the Dark mode tick with a theme, so a settings file written before 1.7.0 has to arrive at
        # the same answer, and say so in the log. Written to the temp folder, as everything else here is.
        kept = (WORK / "settings.json").read_text(encoding="utf-8")
        try:
            for dark, wanted in ((True, "dark"), (False, "light")):
                (WORK / "settings.json").write_text(json.dumps({"minutes": 4, "dark_mode": dark}), encoding="utf-8")
                moved = module.load_settings()
                check(f"an old settings file with the Dark mode tick at {dark} keeps that answer",
                      moved["theme"] == wanted and moved["minutes"] == 4,
                      f"became {moved['theme']}, {moved['minutes']} minutes")
            (WORK / "settings.json").write_text(json.dumps({"theme": "matcha", "dark_mode": True}), encoding="utf-8")
            check("a theme you have chosen is not overruled by the old dark_mode key",
                  module.load_settings()["theme"] == "matcha")
            check("the move across from the Dark mode tick is written in the log",
                  "Dark mode tick" in (WORK / "oled_screensaver.log").read_text(encoding="utf-8"))
        finally:
            (WORK / "settings.json").write_text(kept, encoding="utf-8")

        icons = {key: module.make_tray_image(module.tray_rgba(theme["accent"]),
                                             bool(theme["dark"])).tobytes()
                 for key, theme in module.THEMES.items()}  # tobytes, not the Pillow call that is on its way out
        check("the tray icon is drawn in the theme's own accent", len(set(icons.values())) == len(icons),
              f"{len(icons)} themes, {len(set(icons.values()))} different icons")

        def luminance(rgb):  # a rough 'how bright is this', enough to say a moon reads against its tile
            r, g, b = (c / 255 for c in rgb)
            return 0.2126 * r + 0.7152 * g + 0.0722 * b

        palettes = {key: module.icon_art.palette_for(theme) for key, theme in module.THEMES.items()}
        check("every theme's icon palette has a moon that reads against its own tile",
              all(abs(luminance(p["moon"]) - luminance(p["tile_top"])) > 0.5
                  and all(0 <= c <= 255 for rgb in p.values() for c in rgb) for p in palettes.values()),
              f"{len(palettes)} themes derived from the theme table")
        drawn = {key: module.theme_icon_path(key, theme).read_bytes() for key, theme in module.THEMES.items()}
        check("each theme draws its own window icon, as a real .ico",
              all(data[:4] == b"\x00\x00\x01\x00" for data in drawn.values())
              and len(set(drawn.values())) == len(drawn),
              f"{len(drawn)} themes, {len(set(drawn.values()))} different icons")
        keep_media = module.media_app_running
        try:
            module.media_app_running = lambda: "spotify"
            with_player = app.pause_reason()
            module.media_app_running = lambda: None
            without_player = app.pause_reason()
        finally:
            module.media_app_running = keep_media
        check("a running media app is a reason to stay out of the way",
              "spotify" in (with_player or "") and "media app" not in (without_player or ""),
              f"{with_player} against {without_player}")
        probe = module.media_app_running()
        check("the media-app probe answers without raising", probe is None or isinstance(probe, str), repr(probe))
        check("a purchase date becomes a panel age a person reads",
              module.panel_age_months("2024-03-15", (2026, 12, 6)) == 32
              and module.age_words(32) == "about 2 years 8 months"
              and module.panel_age_months("2030-01-01", (2026, 12, 6)) is None
              and module.panel_age_months("not a date", (2026, 12, 6)) is None
              and module.panel_age_months("", (2026, 12, 6)) is None)
        check("screen notes keep usable dates and serials only",
              module.clean_screen_notes({"SIG": {"bought": "2024-03-15", "serial": " ABC "},
                                         "JUNK": {"bought": "yesterday", "serial": ""},
                                         5: {"bought": "2024-01-01"}})
              == {"SIG": {"bought": "2024-03-15", "serial": "ABC"}})
        if app._displays:
            app.s["screen_notes"] = {module.display_signature(app._displays[0]): {"bought": "2024-03-15",
                                                                                 "serial": ""}}
            app.update_stats_view(force=True)
            care = str(app.care_view.cget("text"))
            check("the care log says the panel's age and how long it has been lit",
                  "months old" in care and "lit" in care, " | ".join(care.splitlines()[:1]))
            app.s["screen_notes"] = {}
        check("a purchase date written the way a person writes it becomes ISO",
              module.parse_bought_date("2024-03-15") == "2024-03-15"
              and module.parse_bought_date("31/12/2024") == "2024-12-31"
              and module.parse_bought_date("13/6/2024") == "2024-06-13"
              and module.parse_bought_date("yesterday") is None
              and module.parse_bought_date("") is None)
        ambiguous = module.parse_bought_date("6/12/2026")
        check("an ambiguous slash date follows this PC's own order",
              ambiguous == ("2026-12-06" if module.short_date_day_first() else "2026-06-12"), ambiguous)
        keep_steam = module.steam_installed
        try:
            module.steam_installed = lambda: True
            steam_page = module.we_store_page()
            module.steam_installed = lambda: False
            site_page = module.we_store_page()
        finally:
            module.steam_installed = keep_steam
        check("the Wallpaper Engine offer goes to Steam when Steam is here, to the maker's site when not",
              steam_page.startswith("steam://") and site_page.startswith("https://"), f"{steam_page} / {site_page}")
        was_we = app.we_dir
        app.we_dir = None
        app.refresh_we_get_button()
        offered = app.we_get_btn.winfo_manager() != ""
        app.we_dir = "somewhere, for the test"
        app.refresh_we_get_button()
        quiet = app.we_get_btn.winfo_manager() == ""
        app.we_dir = was_we
        app.refresh_we_get_button()
        check("the app offers to get Wallpaper Engine exactly while it cannot find one",
              offered and quiet, f"offered={offered}, quiet={quiet}")
        keep_pad = module.gamepad_active
        try:
            module.gamepad_active = lambda: True
            pad_idle = module.away_seconds()
            module.gamepad_active = lambda: False
            plain_idle = module.away_seconds()
        finally:
            module.gamepad_active = keep_pad
        check("a gamepad in use counts as being home: the idle clock says zero",
              pad_idle == 0.0 and abs(plain_idle - module.idle_seconds()) < 2,
              f"pad={pad_idle}, plain={plain_idle}")
        check("a stick's resting place is learned, held while it moves, and followed when it sits still",
              module._stick_busy((1000, 0, 0, 0), None) == (False, (1000, 0, 0, 0))
              and module._stick_busy((9000, 0, 0, 0), (1000, 0, 0, 0)) == (True, (1000, 0, 0, 0))
              and module._stick_busy((1200, 0, 0, 0), (1000, 0, 0, 0)) == (False, (1200, 0, 0, 0)))
        check("the gamepad probe answers without raising, even with no pad here",
              isinstance(module.gamepad_active(), bool))
        if app._displays:
            sig = module.display_signature(app._displays[0])
            app.stats.setdefault("rest", {})[sig] = float(module.REST_REMINDER_HOURS + 50)
            app.stats.setdefault("reminded", {})[sig] = 0.0
            notices = []

            class _QuietTray:  # the real tray draws on its own thread; a notice here is just words to count
                def notify(self, title, message):
                    notices.append(title)

            keep_tray = app.tray
            app.tray = _QuietTray()
            try:
                app.remind_pixel_clean()
                first = len(notices)
                app.remind_pixel_clean()  # within the week: no second notice
            finally:
                app.tray = keep_tray
                app.stats["rest"].pop(sig, None)
                app.stats["reminded"].pop(sig, None)
            check("a screen past its lit-hour guide gets a tray notice, and not a second one within the week",
                  first == 1 and len(notices) == 1, f"first={first}, then={len(notices)}")
        stats_backup = module.STATS_FILE.read_bytes() if module.STATS_FILE.exists() else None
        try:
            module.STATS_FILE.write_text(json.dumps({"days": {"2026-12-06": {"on": 60, "black": 0}},
                                                     "rest": {"SIG": 12.5}}), encoding="utf-8")
            loaded = module.load_stats()
            check("older stats files gain the reminder memory without losing what they held",
                  loaded.get("reminded") == {} and loaded.get("rest") == {"SIG": 12.5}
                  and loaded["days"]["2026-12-06"]["on"] == 60)
        finally:
            if stats_backup is None:
                module.STATS_FILE.unlink(missing_ok=True)
            else:
                module.STATS_FILE.write_bytes(stats_backup)
        copy_dir = Path(tempfile.mkdtemp(prefix="oled-logcopy-"))
        try:
            wrote = module.save_log_copy(copy_dir)
            check("the log's dated copy is written where help is asked for, and matches the log",
                  wrote.exists() and wrote.name.startswith("oled-screensaver-log-")
                  and wrote.read_bytes() == module.LOG_FILE.read_bytes(), wrote.name)
        finally:
            shutil.rmtree(copy_dir, ignore_errors=True)
        check("the Desktop folder resolves to somewhere real, however OneDrive moved it",
              module.desktop_folder().is_dir(), str(module.desktop_folder()))

        # ----- native Windows wallpaper: the fallback when there is no Wallpaper Engine -----
        keep_driver, keep_we = app.s.get("wallpaper_driver"), app.we_dir
        try:
            app.we_dir = Path(HERE)  # stand in for 'Wallpaper Engine found'
            app.s["wallpaper_driver"] = "auto"
            auto_with = app.active_driver()
            app.we_dir = None
            auto_without = app.active_driver()
            app.we_dir = keep_we
            app.s["wallpaper_driver"] = "engine"
            forced_engine = app.active_driver()
            app.s["wallpaper_driver"] = "windows"
            forced_windows = app.active_driver()
        finally:
            app.s["wallpaper_driver"], app.we_dir = keep_driver, keep_we
        check("the driver follows Wallpaper Engine when auto, and obeys a forced choice",
              (auto_with, auto_without, forced_engine, forced_windows) == ("engine", "windows", "engine", "windows"),
              f"auto {auto_with}/{auto_without}, engine {forced_engine}, windows {forced_windows}")
        black = module.native_black_image()
        check("the black wallpaper image is a real file with something in it",
              bool(black) and Path(black).exists() and Path(black).stat().st_size > 0, str(black))
        bmp_dir = Path(tempfile.mkdtemp(prefix="oled-native-"))
        try:
            bmp_path = bmp_dir / "black.bmp"
            module._write_black_bmp(bmp_path, 8, 6)
            data = bmp_path.read_bytes()
            check("the hand-written black BMP is a real 24-bit bitmap",
                  data[:2] == b"BM" and int.from_bytes(data[18:22], "little") == 8
                  and int.from_bytes(data[22:26], "little", signed=True) == 6
                  and int.from_bytes(data[28:30], "little") == 24, data[:2].decode())
        finally:
            shutil.rmtree(bmp_dir, ignore_errors=True)
        keep = {"wp": module.native_wallpaper_path, "set": module.set_native_wallpaper,
                "black": module.native_black_image, "min": module.minimise_windows,
                "hide": app.hide_extras, "show": app.show_extras, "driver": app.s.get("wallpaper_driver")}
        calls = []
        try:
            module.native_wallpaper_path = lambda: r"C:\fake\wallpaper.jpg"
            module.native_black_image = lambda: r"C:\fake\black.png"
            module.set_native_wallpaper = lambda p: calls.append(("set", str(p))) or True
            module.minimise_windows = lambda *a, **k: []
            app.hide_extras = lambda: None
            app.show_extras = lambda: None
            app.s["wallpaper_driver"] = "windows"
            module.NATIVE_STATE_FILE.unlink(missing_ok=True)
            went_black = app.go_black()
            saved = module.NATIVE_STATE_FILE.read_text(encoding="utf-8") if module.NATIVE_STATE_FILE.exists() else ""
            calls.clear()
            app.restore()  # the saved state is there, so restore() puts the wallpaper back
            state_gone = not module.NATIVE_STATE_FILE.exists()
        finally:
            module.native_wallpaper_path, module.set_native_wallpaper = keep["wp"], keep["set"]
            module.native_black_image, module.minimise_windows = keep["black"], keep["min"]
            app.hide_extras, app.show_extras = keep["hide"], keep["show"]
            app.s["wallpaper_driver"] = keep["driver"]
            module.NATIVE_STATE_FILE.unlink(missing_ok=True)
        check("going black through Windows' wallpaper remembers the picture, sets black, and puts it back",
              went_black is True and json.loads(saved) == [[None, r"C:\fake\wallpaper.jpg"]]
              and calls == [("set", r"C:\fake\wallpaper.jpg")] and state_gone,
              f"black={went_black}, saved={saved}, calls={calls}")
        keep_wp, keep_driver2 = module.native_wallpaper_path, app.s.get("wallpaper_driver")
        try:
            module.native_wallpaper_path = lambda: ""
            app.s["wallpaper_driver"] = "windows"
            module.NATIVE_STATE_FILE.unlink(missing_ok=True)
            refused = app.go_black()
            no_state = not module.NATIVE_STATE_FILE.exists()
        finally:
            module.native_wallpaper_path, app.s["wallpaper_driver"] = keep_wp, keep_driver2
            module.NATIVE_STATE_FILE.unlink(missing_ok=True)
        check("with no wallpaper showing, native mode refuses to black rather than lose the desktop",
              refused is False and no_state, f"refused={refused}")
        pill = {}
        for key in ("sakura", "ai"):  # the pill's colour is owned by set_chip, not by the widget walker
            app.theme_var.set(app._theme_label(key))
            app.on_theme()
            root.update()
            pill[key] = str(app.state_chip.cget("fg"))
        check("the state pill takes the new theme's colour", pill["sakura"] != pill["ai"],
              f"blossom {pill['sakura']} against indigo {pill['ai']}")
        app.theme_var.set(app._theme_label("dark"))
        app.on_theme()
        root.update()

        print()
        ink = module.THEMES["dark"]  # the four ways the tray icon can be drawn, drawn the way _tray_image draws them
        states = {state: module.make_tray_image(module.tray_rgba(ink["bad"] if state == "problem" else ink["accent"]),
                                                True, state).tobytes()
                  for state in ("watch", "black", "paused", "problem")}
        check("the tray icon shows what the app is doing", len(set(states.values())) == 4,
              f"4 states, {len(set(states.values()))} different drawings")
        app.refresh_tray(force=True)  # any fault in the redraw path shows up in the error count below
        if not quick and app.tray:
            for state in ("watch", "black", "paused", "problem"):  # all four, so they can be compared
                role = "bad" if state == "problem" else "accent"
                image = module.make_tray_image(module.tray_rgba(ink[role]), True, state)
                image.resize((224, 224), module.Image.NEAREST).save(SHOTS / f"tray-{state}.png")
        if app.tray:
            texts = [str(item.text) for item in app.tray.menu]
            missing = [word for word in ("Open", "Test now", "Snooze", "Quit", "Turn the screensaver on",
                                         "Make the taskbar background clear", "Hide the taskbar (auto-hide)",
                                         "Black out every screen") if word not in texts]
            check("the tray menu offers the switches from the window", not missing, "no " + ", ".join(missing[:3]))
            # pystray builds that menu on its own thread, and Tk only answers questions on the main one. Reading a
            # widget in there throws, and it throws inside pystray, where it looks like a broken tray, not a bug.
            # Testing the menu on the main thread would never find that, so this asks from another thread.
            seen = []

            def read_menu_off_thread():
                try:
                    for item in app.tray.menu:
                        seen.append((str(item.text), bool(item.enabled)))
                except Exception as exc:
                    seen.append(f"raised {exc!r}")

            worker = threading.Thread(target=read_menu_off_thread)
            worker.start()
            worker.join(10)
            raised = [row for row in seen if isinstance(row, str)]
            check("the tray menu's words can be read from the tray's own thread",
                  not raised and len(seen) >= 8, "; ".join(raised) or f"{len(seen)} lines read off-thread")
            # checked and enabled come back already worked out (pystray calls the callables we passed it when the
            # menu is built), so read them as the answers they are
            ticks = {str(i.text): bool(i.checked) for i in app.tray.menu}
            check("the tray's ticks say what the app really has",
                  ticks.get("Turn the screensaver on") == bool(app.s["enabled"]) and
                  ticks.get("Black out every screen") == bool(app.s["black_all_screens"]),
                  f"screensaver {ticks.get('Turn the screensaver on')}, all screens "
                  f"{ticks.get('Black out every screen')}")
            check("a state word is not something you can click",
                  not any(bool(i.enabled) for i in app.tray.menu if str(i.text) == app._tray_hint()))
            check("the top of the tray menu says what the app is doing",
                  texts[0].startswith(str(app.state_chip.cget("text"))), texts[0])

            def end_is_live():
                sub = next(i for i in app._tray_menu() if str(i.text) == "Snooze")
                return bool(next(i for i in sub.submenu if str(i.text) == "End snooze now").enabled)

            waits = [str(i.text) for i in next(i for i in app._tray_menu() if str(i.text) == "Snooze").submenu]
            check("the snooze menu has four waits and a way to end one",
                  all(word in waits for word in ("15 minutes", "30 minutes", "1 hour", "2 hours",
                                                 "End snooze now")), ", ".join(w for w in waits if w != "- - - -"))
            before, was_snoozed = end_is_live(), app._snooze_left()
            app.set_snooze(30)
            during = end_is_live()
            app.set_snooze(0)
            check("ending a snooze is offered while one is running and not otherwise",
                  before == was_snoozed and during and not end_is_live(), f"{before} -> {during} -> {end_is_live()}")
            check("the tray's tooltip says the state in words",
                  app._tray_hint().startswith(str(app.state_chip.cget("text"))), app._tray_hint())

            # a tick in the tray has to change the same setting the window's control changes, through the same
            # handler - so go through the handler, and check the saved setting moved, then put it back
            switches = (("the screensaver", "enabled", "enabled"),
                        ("the clear taskbar", "clear", "taskbar_clear"),
                        ("blacking out every screen", "all", "black_all_screens"))
            moved = []
            for what, which, key in switches:
                before = bool(app.s[key])
                app.toggle_from_tray(which)
                if bool(app.s[key]) != before:
                    moved.append(what)
                app.toggle_from_tray(which)  # back as it was, so nothing after this is surprised
            check("a tick chosen in the tray changes the setting it names", len(moved) == len(switches),
                  ", ".join(moved) if len(moved) == len(switches) else f"only {', '.join(moved) or 'nothing'}")
            # the tray's thread is not allowed to touch any of this, so all it can do is leave a note for the loop
            app.tray_queue.put("snooze:30")
            app.tick()
            check("a choice made in the tray menu is picked up by the main loop and acted on",
                  app._snooze_left() >= 29, f"{app._snooze_left()} min left")
            app.set_snooze(0)
            asked = []
            module.set_taskbar_hidden = lambda hidden: asked.append(bool(hidden))  # free to ask; nothing moves
            was = bool(app.taskbar.get())
            app.toggle_from_tray("taskbar")
            check("auto-hide from the tray asks Windows, then says what Windows really has",
                  asked == [not was] and bool(app.taskbar.get()) == was,
                  f"asked for {'hiding' if not was else 'showing'}, Windows still says {app.taskbar.get()}")

        ttb_doors(module)  # the TranslucentTB hand-off, entirely in a temp folder
        look_words = button_words(app._pages["Taskbar & looks"][1])
        if app._xaml_taskbar:
            check("the Taskbar card offers the TranslucentTB hand-off on a XAML taskbar",
                  any("TranslucentTB" in w for w in look_words), str(look_words))
        else:
            check("the Taskbar card keeps its plain words on a classic taskbar",
                  not any("TranslucentTB" in w for w in look_words), str(look_words))

        update_checks(app, module, root)  # the updater, with a fake release and no internet

        app.scale_slider.set(140)
        app.on_scale()
        settle(root)
        tall = app.root.winfo_height()
        # the same doors at the biggest text size: a row that fits at 100% is not automatically a row that fits at
        # 140%, and that clipping only ever shows up once somebody turns the words up
        big = []
        for index, name in enumerate(names):
            app.tabs.select(index)
            app.on_tab_changed()
            settle(root)  # the window has just been resized by the text size, and the page follows a moment later
            fold, tight, rows = layout_checks(app, root)
            big += fold + tight + rows
        check("nothing is squeezed at Text size 140%", not big, ", ".join(big[:3]))
        app.tabs.select(0)
        app.on_tab_changed()
        settle(root)
        if not quick:
            shoot("text-140.png")
        app.scale_slider.set(100)
        app.on_scale()
        settle(root)
        check("Text size 140% grows the window, and 100% fits back", tall > high and app.scale == 1.0,
              f"140% was {tall}px tall, now scale {app.scale}")

        print()
        for event in EVENTS:
            app.windows_event(event)
            app.tick()  # one round of the main loop, so a handler that breaks the loop shows up here
            root.update()
        check("lock, unlock, sleep, wake and a screen change are all handled", module.ERROR_COUNT == 0,
              str(app._events_seen))
        health = app.health_checks()
        check("the health check runs and mentions the Windows watcher",
              any("Watches Windows" in line or "Can't listen for Windows" in line for line in health),
              f"{len(health)} checks")
        check("the health check says what kind of panel each screen has",
              any("Panels:" in line for line in health))
        check("the health check says what Windows' own screensaver is doing",
              any("Windows' own screensaver" in line for line in health))
        check("the header does not cry problem while nothing is wrong", not app.warn_label.winfo_ismapped(),
              "the red pill is on the header")
        state = module.windows_screensaver()
        check("this app can read Windows' own screensaver setting", isinstance(state["runs"], bool),
              f"runs={state['runs']} chosen={state['chosen']} {state['name']!r} after {state['minutes']} min")
        check("the Screensaver tab says what Windows has set", len(app.screensaver_note.cget("text")) > 20,
              app.screensaver_note.cget("text")[:50])

        # each screen judged on its own: two invented monitors, so this checks the same way on any PC
        oled = {"brand_code": "AUS", "brand": "ASUS", "name": "XG27ACDMS", "product_code": 0x271B,
                "number": 1, "primary": True, "hdr_min": 7.0052e-05, "hdr_max": 455.5}
        lcd = {"brand_code": "MSI", "brand": "MSI", "name": "G272QPF E2", "product_code": 0x4CD3,
               "number": 2, "primary": False, "hdr_min": 0.04, "hdr_max": 302.0}
        plain = dict(app.s, panel_overrides={}, display_models={}, panel_type="auto")
        both = module.build_display_report([oled, lcd], plain, False, 2)
        check("the two screens are judged separately, each from its own data",
              "XG27ACDMS is an OLED model from ASUS" in both and "needs a backlight" in both)
        check("the makers' menu steps appear only for the screen that needs them",
              "ON THE MONITOR ITSELF - ASUS" in both and "ON THE MONITOR ITSELF - MSI" not in both)
        check("what a monitor reports about its brightness is written out honestly",
              "darkest 0.00007 nits" in both and "darkest 0.04 nits" in both)
        forced = module.build_display_report([oled, lcd],
                                             dict(plain, panel_overrides={module.display_signature(lcd): "oled"}),
                                             False, 2)
        check("your own answer for one screen is obeyed, and said out loud",
              "ON THE MONITOR ITSELF - MSI" in forced and "you said it is an OLED" in forced and
              "no OLED care needed" not in forced)
        typed = module.build_display_report([oled, lcd],
                                            dict(plain, display_models={module.display_signature(oled): "PG32UCDM"}),
                                            False, 2)
        rows = {number: next(line for line in typed.splitlines() if line.startswith(f"DISPLAY {number}"))
                for number in (1, 2)}
        check("a model number describes only the screen it was typed for",
              "PG32UCDM" in rows[1] and "PG32UCDM" not in rows[2], f"{rows[1][:38]} | {rows[2][:38]}")
        check("the panel summary names every screen this app can see",
              all(f"Display {d.get('number')}" in module.panel_summary(app._displays, app.s) for d in app._displays),
              module.panel_summary(app._displays, app.s)[:60])
        if app._displays:
            check("the Screens tab says what it read from the screen you picked",
                  "What this app reads in" in app.panel_note.cget("text"), app.panel_note.cget("text")[:50])

        # the four things the Screens tab can now do. Their helpers and buttons are checked here; the windows they
        # would put on your screens are never opened by a test, because they would flash the room.
        plan = module.test_pattern_plan()
        dead = module.dead_pixel_plan()
        check("the burn-in check is white, grey and the three primaries, each for a few seconds",
              [colour for colour, _ in plan] == ["white", "grey", "red", "green", "blue"]
              and all(seconds > 0 for _, seconds in plan)
              and all(colour in module.PATTERN_COLORS for colour, _ in plan), str(plan))
        check("the dead-pixel check goes through every primary, then white",
              [colour for colour, _ in dead] == ["red", "green", "blue", "white"]
              and all(seconds > 0 for _, seconds in dead)
              and all(colour in module.PATTERN_COLORS for colour, _ in dead), str(dead))
        check("no test field is black, because on an OLED black is the pixels switched off",
              "black" not in {c for c, _ in plan} | {c for c, _ in dead}
              and "black" not in module.PATTERN_COLORS,
              "a black field would turn the pixels off and show nothing the others miss")
        check("the warranty search names the brand and model, and falls back to a plain one",
              module.warranty_search_query("ASUS XG27ACDMS") == "ASUS XG27ACDMS warranty RMA support"
              and "dead pixels" in module.warranty_search_query(""),
              module.warranty_search_query("ASUS XG27ACDMS"))
        grey = module.grey_pattern_plan()
        check("the banding test walks grey fields from dark to light, and its greys are real greys",
              all(0 < level < 1 for level, _ in grey)
              and all(a < b for (a, _), (b, _) in zip(grey, grey[1:]))
              and all(seconds > 0 for _, seconds in grey)
              and all(re.fullmatch(r"#[0-9a-f]{6}", module.level_to_grey(level)) for level, _ in grey),
              f"{len(grey)} fields, {module.level_to_grey(grey[0][0])} to {module.level_to_grey(grey[-1][0])}")
        check("a model the maker's sheet names is called the kind of OLED it is, and one it does not name is not "
              "guessed",
              module.panel_verdict({"brand": "ASUS", "name": "XG27ACDMS"}, "XG27ACDMS")["detected"] == "qd-oled"
              and module.panel_verdict({"brand": "ASUS", "name": "XG27AQDMG"}, "XG27AQDMG")["detected"] == "woled"
              and module.panel_verdict({"brand": "", "name": "ZZZ", "hdr_min": 0.0005},
                                       "ZZZ")["detected"] == "oled",
              "XG27ACDMS / XG27AQDMG / an OLED with no kind named")
        check("the panel answer can say WOLED or QD-OLED",
              {"woled", "qd-oled"} <= {key for key, _ in app.panel_modes},
              ", ".join(key for key, _ in app.panel_modes))
        mons = module.list_monitors()
        plans = module.screen_number_plans()
        check("every screen has a place for its number to land, before anything is shown",
              len(plans) == len(mons) and all(w > 0 and h > 0 for _n, _x, _y, w, h, _p in plans)
              and sum(1 for row in plans if row[-1]) == sum(1 for m in mons if m["primary"]),
              f"{len(plans)} plan(s) for {len(mons)} screen(s)")
        check("Windows says what every connected screen is running at right now",
              all(module.current_mode(m["device"]) for m in mons), f"{len(mons)} screen(s)")
        check("each screen's mode is judged against Windows' own list of modes, not the monitor's data",
              all(isinstance(module.mode_verdict(m["device"]), list) for m in mons), f"{len(mons)} screen(s)")
        screens_index = next(i for i, t in enumerate(app.tabs.tabs()) if app.tabs.tab(t, "text") == "Screens")
        app.tabs.select(screens_index)
        app.on_tab_changed()
        settle(root)
        words = button_words(app._pages["Screens"][1])
        missing = [w for w in ("Show screen numbers", "Check my panel for burn-in", "Check for greyscale banding",
                               "Look for dead pixels", "Reset lit hours", "Open display settings",
                               "Look up warranty and RMA")
                   if w not in words]
        check("the Screens tab offers all four new buttons, and the test has not pressed any of them",
              not missing, ", ".join(missing) or f"{len(words)} buttons on the page")
        if app._target_display():
            check("the mode card says what the chosen screen is running at",
                  "is running at" in str(app.mode_note.cget("text")), str(app.mode_note.cget("text"))[:60])

        # the pixel-care hours: counted while lit, said on the Screens tab, and put back as they were
        info = app._target_display()
        if info:
            sig = module.display_signature(info)
            rest = app.stats.setdefault("rest", {})
            saved_rest = rest.get(sig)
            try:
                rest[sig] = 0.0
                app._last_stat_t = time.monotonic() - 2.0  # two lit seconds since the last tick
                app.record_time(time.monotonic())
                grew = float(rest.get(sig, 0.0))
                check("lit seconds are counted against the chosen screen's pixel-clean hours",
                      0 < grew < 0.01, f"{grew:.5f} hours in two seconds")
                rest[sig] = module.REST_REMINDER_HOURS + 5
                app.refresh_screen_status()
                over = str(app.rest_note.cget("text"))
                rest[sig] = 1.0
                app.refresh_screen_status()
                under = str(app.rest_note.cget("text"))
                check("the pixel-care line says when the reminder has passed and when it has not",
                      "past the" in over and "Reset lit hours" in over and "more to go" in under,
                      f"{over[:44]!r} | {under[:44]!r}")
            finally:
                if saved_rest is None:
                    rest.pop(sig, None)
                else:
                    rest[sig] = saved_rest
                app.refresh_screen_status()

        # an old statistics file has no pixel-care hours; loading it must not break, and the hours start empty
        stats_file = module.STATS_FILE  # the app's own file, which for a test run is in the temp folder
        kept_stats = stats_file.read_text(encoding="utf-8") if stats_file.exists() else None
        try:
            stats_file.write_text(json.dumps({"days": {"2026-12-01": {"on": 3600.0, "black": 60.0}}}),
                                  encoding="utf-8")
            moved = module.load_stats()
            check("an old statistics file with no pixel-care hours loads, with the hours empty",
                  moved.get("rest") == {} and "2026-12-01" in moved.get("days", {}), str(moved)[:60])
        finally:
            if kept_stats is None:
                stats_file.unlink(missing_ok=True)
            else:
                stats_file.write_text(kept_stats, encoding="utf-8")
        app.refresh_details()
        details = app.details_text.get("1.0", "end")
        check("the Details page fills itself in", len(details) > 300 and "events this session" in details,
              f"{len(details)} characters")
        check("the Details page lists the panels it read", "Panels: Display" in details)
        check("the autostart note is still wired up", isinstance(module.startup_note(), str))
        check("nothing was logged as an error", module.ERROR_COUNT == 0, f"{module.ERROR_COUNT} error(s)")
        check("the temp settings were written, not yours", (WORK / "settings.json").exists())
    finally:
        if app.tray:
            try:
                app.tray.stop()  # the tray icon's own thread is not a background one: without this we never exit
            except Exception:
                pass
        try:
            root.destroy()
        except Exception:
            pass

    print(f"\n{'everything passed' if not FAILURES else 'FAILED: ' + ', '.join(FAILURES)}")
    if not quick:
        print(f"pictures of each screen are in {SHOTS}")
    sys.stdout.flush()
    time.sleep(0.3)  # let the window go away properly before the process ends
    os._exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()

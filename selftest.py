"""Check the interface and the background machinery still work, without touching your settings or your wallpaper.

    python selftest.py          # every tab, both themes, two text sizes, pictures in your temp folder
    python selftest.py --quick  # the same checks, no pictures

It runs from a throw-away copy of the program in your temp folder, so the settings file, statistics and log it
writes are not the ones you use, and it starts with the screensaver switched off: nothing here can black your
screen. Four doors are closed on purpose before the window is built - registering at logon, changing the taskbar,
hiding your icons, switching Windows' own screensaver off - because those reach into Windows itself and a test has
no business doing that. It does ask Wallpaper Engine read-only questions (that is the health check working), and it
may create the black wallpaper project in your Wallpaper Engine folder, which the program does on a normal start
anyway.

Exit code is 0 when everything passed and 1 when something did not, so it can be run before a build.
"""
import ctypes
import importlib.util
import json
import os
import shutil
import sys
import time
from ctypes import wintypes
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("TEMP", str(Path.home()))) / "OLED Screensaver selftest"
SHOTS = WORK / "pictures"
EVENTS = ("lock", "unlock", "sleep", "resume", "displays")
TABS = ("Screensaver", "Wallpaper", "While black", "Appearance", "Display", "Stats", "App", "Details", "About")
FAILURES = []


def check(label, ok, detail=""):
    """Report one result as it happens, and remember it for the exit code."""
    print(f"  [{'ok' if ok else 'XX'}] {label}{': ' + detail if detail else ''}")
    if not ok:
        FAILURES.append(label)
    return ok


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

    keep = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(each)
    user32.EnumWindows(keep, 0)
    return found[0] if found else None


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
    settings = dict(module.DEFAULTS)
    settings.update({"enabled": False, "update_check_startup": False, "sleep_enabled": False, "ui_scale": 100})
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


def main():
    quick = "--quick" in sys.argv
    module = prepare()
    print(f"{module.APP_NAME} {module.APP_VERSION} self-test (screensaver off, working folder {WORK})\n")
    check("the version is a number Windows and Settings can read",
          all(part.isdigit() for part in module.APP_VERSION.split(".")[:2]), module.APP_VERSION)

    import tkinter as tk

    root = tk.Tk()
    app = module.App(root, False)
    try:
        check("the app is listening for Windows events", app._watching_events)
        check("the lock reading is not stuck on locked", not app._locked, f"input desktop reads {module.session_desktop()!r}")
        wide, high = app.root.winfo_width(), app.root.winfo_height()
        check("the window opened at a usable size", wide > 380 and high > 380, f"{wide}x{high}")

        names = [app.tabs.tab(tab, "text") for tab in app.tabs.tabs()]
        check("every tab is there in the expected order", tuple(names) == TABS, ", ".join(names))
        for index, name in enumerate(names):
            app.tabs.select(index)
            app.on_tab_changed()
            root.update()
            filled = widgets_in_page(app)
            if quick:
                check(f"the {name} tab has content", filled > 4, f"{filled} widgets")
            elif check(f"the {name} tab has content", filled > 4, f"{filled} widgets"):
                shoot(f"dark-{index + 1}-{name.lower().replace(' ', '-')}.png")

        print()
        before = app.root.cget("bg")
        app.dark.set(False)
        app.on_change()
        root.update()
        after = app.root.cget("bg")
        check("the light theme recolours the whole window", after != before, f"{before} -> {after}")
        if not quick:
            shoot("light-1-screensaver.png")
        app.dark.set(True)
        app.on_change()
        root.update()

        app.scale_slider.set(140)
        app.on_scale()
        root.update()
        tall = app.root.winfo_height()
        if not quick:
            shoot("text-140.png")
        app.scale_slider.set(100)
        app.on_scale()
        root.update()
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
            check("the Display tab says what it read from the screen you picked",
                  "What this app reads in" in app.panel_note.cget("text"), app.panel_note.cget("text")[:50])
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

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
import shutil
import sys
import threading
import time
import tkinter as tk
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


def layout_checks(app, root):
    """Measure the page that is showing right now: does any card want more width than its column gives it, does
    any heading have to wrap, and does any table lose a column to wrapping? All three mean the columns are too
    tight, and none of them shows up in a screenshot until you look hard for it. Heights are compared against the
    same words in the same font with wrapping turned off, so this asks Tk rather than doing sums.
    Returns (wrapped_headings, too_wide_cards, folded_tables)."""
    control = tk.Label(root, text="")
    root.update_idletasks()
    wrapped, too_wide, folded = [], [], []
    for box, heading in app._cards:
        column = box.master
        if column.winfo_width() <= 4:  # a page that is not showing has no real widths to compare against
            continue
        if box.winfo_reqwidth() > column.winfo_width() + 2:
            too_wide.append(f"{str(heading.cget('text')) if heading else 'an untitled card'} wants "
                            f"{box.winfo_reqwidth()}px, the column gives {column.winfo_width()}px")
        if heading is not None:
            control.configure(text=heading.cget("text"), font=heading.cget("font"), wraplength=0)
            root.update_idletasks()
            if heading.winfo_reqheight() > control.winfo_reqheight() + 2:
                wrapped.append(str(heading.cget("text")))
    for widget, _frame, _wide, _inset in app._wraps:  # a label holding a table lines its columns up with spaces
        text = str(widget.cget("text"))
        if "\n" not in text or not widget.winfo_ismapped():
            continue
        control.configure(text=text, font=widget.cget("font"), wraplength=0)
        root.update_idletasks()
        if widget.winfo_reqheight() > control.winfo_reqheight() + 2:
            folded.append(f"{text.splitlines()[0]!r} and its {text.count(chr(10)) + 1} rows")
    control.destroy()
    return wrapped, too_wide, folded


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
            root.update()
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

        app.scale_slider.set(140)
        app.on_scale()
        root.update()
        tall = app.root.winfo_height()
        # the same doors at the biggest text size: a row that fits at 100% is not automatically a row that fits at
        # 140%, and that clipping only ever shows up once somebody turns the words up
        big = []
        for index, name in enumerate(names):
            app.tabs.select(index)
            app.on_tab_changed()
            root.update()
            fold, tight, rows = layout_checks(app, root)
            big += fold + tight + rows
        check("nothing is squeezed at Text size 140%", not big, ", ".join(big[:3]))
        app.tabs.select(0)
        app.on_tab_changed()
        root.update()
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

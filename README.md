<div align="center">

# OLED Screensaver

<img src="docs/hero.png" alt="The app's icon: a crescent moon resting on an ink tile" width="128">

**Blacks out your screens when you walk away, so an OLED panel does not burn in the taskbar, the icons or a static
game HUD — and gets the taskbar properly see-through instead of grey frosted glass: this app's own effect on
Windows 10, and a one-click hand-off to [TranslucentTB](https://github.com/TranslucentTB/TranslucentTB) on
Windows 11, whose XAML taskbar only that tool can restyle.**

[![Latest release](https://img.shields.io/github/v/release/1delayyy/OLED-Screensaver?label=latest%20release&color=4cc2ff)](../../releases)
![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-202020)
![Made by](https://img.shields.io/badge/made%20by-Delay-202020)

It drives [Wallpaper Engine](https://www.wallpaperengine.io/) to do the blacking: the "screensaver" is a plain
black wallpaper project, so whatever Wallpaper Engine was showing comes straight back when you touch the mouse or
press a key. No Wallpaper Engine? It falls back to Windows' own wallpaper - a black picture set through the plain
Win32 call, put back when you return - so the protection works without it. Nothing about Windows' own screensaver
is touched.

</div>

---

## What it does

### Protection that puts everything back

- **Black screen after you stop**, with a gradual fade option and a schedule.
- **Counts a gamepad as being home**: Windows' own idle clock sees keyboard and mouse only, so a cutscene
  watched on a controller no longer ends mid-scene.
- **Turns the display off** a few minutes after going black, so the panel gets proper rest.
- **Puts everything back**: your wallpaper, your desktop icons, your taskbar, the windows you had open. A crash
  while black is undone on the next start.
- **Keeps the taskbar transparent** through Windows updates, sleep and unlock: it measures how see-through the bar
  actually is and re-applies the effect when Windows paints its own look back over it. On Windows 11 the bar is
  drawn with XAML inside Explorer, which this app's call cannot reach — so there the see-through look is handed to
  [TranslucentTB](https://github.com/TranslucentTB/TranslucentTB) in one click: the app starts it if needed, writes
  `clear` into its live settings file (it reloads a second later, no tray clicking), and measures the result with
  its own on-screen readings. This app never puts code inside Explorer — that is TranslucentTB's job. Without it
  installed, the button asks first and then installs it with winget — free and open source, for the current user
  only, no administrator prompt — or opens the Microsoft Store page where winget is not available.
- **Gets Windows' own screensaver out of the way**: Windows starts its own screensaver on that same idle clock, on
  top of the black screen. The app reads what Windows has chosen, says whether it will really cover the black
  screen, and switches it off with one click - keeping what was set there so it can be put back.
- **Keeps itself up to date.** Once a day it asks GitHub whether a newer release exists, tells you with a
  notification, shows you the release's own notes in a **What's new** window, and - if you say yes - downloads it,
  checks its SHA-256 against the digest GitHub publishes for that file, and swaps its own folder over after closing.
  It refuses to install a file it cannot check, and the next start says whether the swap really took. Untick **Ask
  once a day whether there is a newer version** on the App tab and it never asks again.
- **Starts with Windows** (a value in your own Run key, no services or scheduled tasks), and lives in the tray: its
  icon shows whether the app is watching, black, paused or needs you, and its right-click menu holds the snooze
  waits and the switches you would otherwise open the window for. It also has a health check that says which part of
  it is not working and why.

### ...but not while you are busy

The pause rules step aside for anything that says somebody is still there:

| Rule | What counts as busy |
| --- | --- |
| Fullscreen app | A fullscreen game or video in the foreground, or Windows in busy mode |
| Video | A video player, or a browser tab whose title says video |
| Calls | The microphone or the camera in use |
| Media apps | A music or video player running |
| Games | Steam, Epic, GOG or Xbox folders, plus any programs you add yourself |

### It knows your panels

- **Reports on each monitor separately**: it reads what every screen reports about itself (name, model code, the
  brightness range in its HDR data) and says which ones are OLED and which are LCD, with the evidence written out.
  Only the OLED screens get the makers' care steps - panel cleaning, pixel shift, logo dimming - and a model number
  or "this one is an OLED" answer you type belongs to that one screen, not to all of them.
- **Names the kind of OLED where the maker does.** Where a model's own spec sheet says WOLED or QD-OLED - ASUS's and
  Dell's sheets, matched word for word - the app says so and writes down where it read it; where nothing says, it
  calls it an OLED and says it will not guess, and **Its panel is** lets you tell it per screen.
- **Says which screen is which, and how it is being driven.** **Show screen numbers** puts each screen's Windows
  number on that screen for a few seconds, so the drop-downs can be matched to the real screens. The **Resolution
  and refresh** card says what Windows is really running the chosen screen at, against the most it can do - worked
  out from Windows' own list of modes, because a monitor's own data does not always describe its panel.
- **Keeps a care log per screen.** **Bought on** and **Serial number** per screen feed the Stats tab's **Panel care
  log**: what kind of panel each screen is, how old the purchase date says it is, and how long this app has seen it
  lit, with the 250-hour reminder flagged when it is due.

### It checks the panel, and says so

**Counts the hours each screen has been lit**, and says something at 250 hours so its pixel-clean cycle does not
slip past unnoticed - with a tray notice when it does, even with the window closed, and once a week after -
**Reset lit hours** clears the count once the cycle has run. Three checks look at the panel
itself:

| Check | Covers the screen with | Looks for |
| --- | --- | --- |
| **Check my panel for burn-in** | white, grey, red, green, blue - three seconds each | dark spots on white, uneven patches on grey, ghosts of static things in the colours |
| **Check for greyscale banding** | grey fields from dark to light - two seconds each | faint horizontal bands or patches - the WOLED tell |
| **Look for dead pixels** | red, green, blue, white - two seconds each | a dead pixel, black in every field; a stuck one, lit against fields it does not match |

> None of the fields is black: on an OLED black is the pixels switched off, and what it would show is caught by the
> other fields, save the rare pixel stuck lit in every subpixel at once. All three are a look, not a fix, and the
> monitor's own cycle is the fix.

**And when something is really there**, the Screens tab's **If something is found** section walks the claim:

1. Run the monitor's pixel-clean cycle and check again: some retention fades, and what is left is what you would claim.
2. Know which of the three it is - the checks above say - and count dead pixels if that is it: many makers call a
   few of them within spec and not covered.
3. Write it down while you can: photos straight on and at arm's length, the date, the model number and the serial.
4. Find the receipt and the warranty term. OLED panels are usually two or three years, but the maker's own terms
   are the final word, and some exclude burn-in as misuse.
5. Bought from a retailer recently? Inside the return window that is usually quicker than an RMA.

**Look up warranty and RMA** opens a web search for the maker's own support page for this screen's brand and model,
because those pages move and differ by country.

### ...and it looks after that

<img src="docs/themes.png" alt="The app's icon once per theme: Sumi, Paper, Sakura, Matcha, Ai, Kintsugi, Momiji, Fuji" width="596">

**Eight colour schemes** in the Taskbar & looks tab: the plain dark and light it started with (Sumi 墨 and Paper 和紙)
plus six dark ones named after Japanese colours - Sakura 桜, Matcha 抹茶, Ai 藍, Kintsugi 金継ぎ, Momiji 紅葉 and
Fuji 藤. Each carries the same set of colours, the tray icon takes the chosen theme's accent, and the crescent icon
is redrawn in the theme's own palette - tile from its background, moon from its foreground, halo from its accent -
and the self-test measures that text stays readable in all eight rather than leaving it to be eyeballed.

---

## What you need

- Windows 10 or 11, 64-bit. (Windows 11 is where the taskbar and title-bar work looks right.)
- Wallpaper Engine (recommended, but optional) for blacking one screen at a time and the fullest experience. It
  must run **as the same user** as this app - if it runs as administrator, a normal program cannot tell it what to
  do. It is a paid Steam app, so no script can install it for you: **Get Wallpaper Engine** on the App tab (or
  `setup.bat` when building from source) opens the page where a click installs it. Without it, the app drives
  Windows' own wallpaper instead - every screen blacks at once - which **Drive the black screen with** on the App
  tab controls.
- To build it yourself: Python 3.10 or newer from python.org, with "Add python.exe to PATH" ticked - or let
  `setup.bat` install it for you with winget.
- New here? `setup.bat` checks Windows, Python and Wallpaper Engine in one go: it installs Python when it is
  missing and only needed for building, and opens the right page for Wallpaper Engine when it is not.

---

## Getting it

### Without building

Download the `…-windows-x64.zip` from the [releases page](../../releases), extract it somewhere permanent, and run
`OLED Screensaver.exe`. Keep the `.exe` and the `_internal` folder together - that folder is the rest of the
program. Nothing is installed system-wide and no administrator rights are needed. The only thing it ever fetches is
one question to GitHub about whether a newer version exists, once at startup and about once a day; untick **Ask once
a day whether there is a newer version** on the App tab and it makes no network calls at all.

### Building it yourself

```
build_exe.bat
```

It installs the build tools on first run (PyInstaller, pystray, pillow), makes the icon, and ends with the program
in `dist\OLED Screensaver\`. Then run `Install.bat`: that copies it to `%LocalAppData%\Programs\OLED Screensaver`,
adds a Start menu entry and an entry in Settings → Apps, and starts it. Or just run the `.exe` from wherever the
build put it and skip installing.

---

## Where things live

| | |
| --- | --- |
| Program | `%LocalAppData%\Programs\OLED Screensaver\` when installed, or wherever you put the folder |
| Your settings, statistics, log | `%APPDATA%\OLED Screensaver\` - never in the program folder, so updates and reinstalls keep them |
| The black wallpaper it creates | your Wallpaper Engine `projects\myprojects\Idle Black\` |

Uninstall from Settings → Apps (or `Uninstall.bat`). It puts back anything it changed on your desktop, and asks
separately whether to delete your settings.

---

## If something is not working

Open **Details** at the top right of the window and press **Run health check**: it lists what it found, starting with
whatever is broken. Picking any tab puts the report away again. **Open log** - on Details, or on the App tab -
opens the log file and leaves a dated copy on your Desktop, so there is a file to attach when asking for help.

| What you see | What it usually is |
| --- | --- |
| "Wallpaper Engine didn't answer" | It is probably running as administrator, or not running. |
| The taskbar looks solid again | Windows painted its own look back. The Taskbar & looks tab has a **Check if it works** button that measures the bar with the effect off and on and tells you which layer is refusing; the app re-applies it on its own otherwise. On Windows 11 the bar is XAML-drawn, so full see-through is TranslucentTB's job — the same tab has the hand-off button, and **Check if it works** measures through TranslucentTB's settings file when it is installed. |
| "Windows refused the autostart entry" | Antivirus blocks autostart entries for programs it does not know, and this app deliberately does not try to sneak past that: allow the program in your antivirus software, then untick and tick the box again. An install to `%LocalAppData%\Programs` gives you a stable path to allow. |
| A picture again a few minutes after going black | Windows' own screensaver is starting on top of the black screen. The Screensaver tab names it and has a button to switch it off, and the health check says so too. |
| Nothing happens when idle | Check the schedule, the snooze timer, and that the pause-when-busy rules are not matching something in the foreground. |

Before a release, run `python selftest.py`: it drives every tab, every theme, the tray menu and two text sizes from a
throw-away copy of the program in your temp folder, so it cannot touch your settings or black your screen. It also
measures text contrast in all eight colour schemes rather than leaving that to be eyeballed. Exit code 0 means it
passed.

---

## How it is put together

One file, `idle_black_app.py` - the interface, Wallpaper Engine's command line, the Windows calls for the taskbar,
the monitors and the session. `selftest.py` drives it for testing; `icon_art.py` is the icon art, shared by
`make_icon.py` (which builds the shipped .ico) and by the app itself, which redraws the window icon per theme from
the same module; `CHANGELOG.md` lists what came in each version.
The interface is built from a small colour table per theme and a handful of widgets (a slider, a checkbox, cards,
scrolling pages), so a theme change recolours everything at once.

Made by Delay.
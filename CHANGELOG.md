# Change log

The numbers here are the ones the app reports — top-left of the window, and in Settings → Apps once installed.
Dates are when each version first ran.

What changed inside 1.1.0 to 1.2.2 was never written down, so those five builds are described together as one
stretch. That section was written by comparing 1.0.0's source with 1.2.3's function by function: the features are
right, the split between those builds is not.

---

## 1.10.7 — 6 December 2026

### Added

- **The fully see-through taskbar on Windows 11 — by hand-off, honestly.** Windows 11 draws the taskbar with
  XAML inside Explorer, and Windows paints its own look back over this app's clear call, so on those builds the
  clear and fade options alone cannot reach the fully transparent look (the one TranslucentTB delivers by
  restyling the bar from inside `explorer.exe` — its 2026.4 release is what fixed it on build 26300.10075). This
  app never puts code inside Explorer, so instead it hands the job over: the Taskbar & looks card says what is
  really going on, and its new button starts TranslucentTB if it is not running, writes `clear` into its live
  settings file — it reloads about a second after the save, no clicking in its tray menu — and then measures
  the bar with this app's own on-screen readings. Without TranslucentTB installed, the button asks first and
  then installs it with winget — the free, open-source package from its own project's repository, installed
  for the current user only, with no administrator prompt — and carries on with the same hand-off; where
  winget is not available it opens the Microsoft Store page instead. **Check if it works** now runs the
  before/after measurement through TranslucentTB's
  own settings file (solid `opaque` vs `clear`, alternating, exactly as the plain check alternates the app's
  two layers), and puts the desktop look back to whatever the file asked for when it ends. The settings file
  is parsed the way TranslucentTB reads it — comments and trailing commas allowed — and a file that cannot be
  parsed is never written over. Windows 10 machines keep the plain card and the plain check.

### Fixed

- **The measurement no longer misreads an auto-hidden taskbar.** Both checks held the bar out for themselves
  only when it happened to be parked at the moment the button was pressed. With auto-hide on, the bar slides
  out when the mouse reaches it and back in when the mouse leaves — so a check started while the bar was out
  could measure nothing but the parked window, and said a full-screen game or a locked screen was in the way.
  Now the bar is held out for the whole check whenever auto-hide is on, and put back the way it was when the
  check ends — and a failure says which of the two it actually saw.

---

## 1.10.6 — 6 December 2026

### Added

- **Native Windows wallpaper support - the protection now works without Wallpaper Engine.** When Wallpaper
  Engine is not found, or you choose it yourself, the app drives Windows' own wallpaper instead: it remembers
  the picture that is showing, sets a black one through `SystemParametersInfo` - the plain Win32 call every
  wallpaper-changing program uses, with no COM anywhere near your PC - and puts yours back when you return,
  under the fit you already had. A new **Drive the black screen with** picker on the App tab offers
  Auto-detect (Wallpaper Engine first), Wallpaper Engine, or Windows wallpaper. The honest limit: native mode
  blacks every screen at once, because blacking one screen at a time is what a wallpaper app is for.

---

## 1.10.5 — 6 December 2026

### Added

- **A gamepad counts as being home.** Windows' own idle clock sees keyboard and mouse only, so a cutscene
  watched on a controller used to be blacked out mid-scene. The app now polls XInput - a plain DLL call, no COM
  - and treats a held button, a pulled trigger or a moving stick as someone at the PC. A pad resting tilted on
  a desk is not taken for play: each stick's resting place is learned, held while it moves, and followed when
  it sits still.
- **The pixel-clean reminder reaches the tray.** A screen past its 250 lit hours gets a Windows notification
  even with the window closed - the reminder the care log had been keeping to itself - and then once a week
  after, so the cycle is not missed. The spacing is remembered in the stats file: a restart does not re-notify,
  and 'Reset lit hours' starts the count over.
- **The log, and a copy for anyone asking for help.** 'Open log' on the App tab (and on Details, as before)
  opens the log file and leaves a dated copy on the Desktop - finding %APPDATA% should never be the first step
  of getting help.

---

## 1.10.4 — 6 December 2026

### Added

- **A first-run script, and an in-app offer for the one thing a script cannot install.** `setup.bat` checks
  Windows, Python and Wallpaper Engine in one go: it installs Python with winget when it is missing and only
  needed for building, and it opens the right page for Wallpaper Engine when it is not - a paid Steam app, so
  the honest maximum is the correct page and a person's one click. The app itself grows **Get Wallpaper
  Engine** on the Wallpaper Engine card, shown exactly while the app cannot find one, which opens the same
  click.

---

## 1.10.3 — 6 December 2026

### Added

- **A panel care log.** The Screens tab's monitor card takes **Bought on** and **Serial number** per screen, and
  the Stats tab's **Panel care log** turns them into one line per screen: what kind of panel it is, how old the
  purchase date says it is, and how long this app has seen it lit, with the 250-hour pixel-clean reminder flagged
  when it is due. The date is read the way a person writes it - ISO, or the order this PC's Windows shows dates in
  - and a date that is not a real day is refused with a word in the status line rather than quietly dropped or
  carried into an age.

---

## 1.10.2 — 6 December 2026

### Added

- **Holds off while music or video is on.** A new tick, "Hold off while a music or video app is running", joins the
  pause rules: a known player being up is a reason not to black out, the way a game sitting on its menu already
  was. The honest answer to "is sound flowing right now" lives in Windows' Core Audio, behind COM calls that
  misbehave badly enough on some machines that an app which must never crash will not lean on it; the list of
  players is the same kind of signal the games and calls already use. A player left running but paused counts
  too - closing it is the way to say you are really away.

---

## 1.10.1 — 6 December 2026

### Changed

- **The icon is new, and follows your theme.** The crescent now rests on an ink-gradient tile with a bezel
  catch-light along its top edge and a soft halo around the moon, and picking a theme redraws the window icon in
  that theme's own palette: tile from its background, moon from its foreground, halo from its accent. The tray icon
  already took the chosen theme's accent; now the window icon does too, and both the shipped .ico and the per-theme
  icons are drawn from one shared art module, so they cannot drift apart.

---

## 1.10.0 — 6 December 2026

### Added

- **The burn-in check shows the primaries too.** White, grey, red, green and blue, three seconds each: ghosts of
  anything static that was left in one colour show in the colours they were left in, not only as dark spots on
  white.
- **A dead-pixel check of its own.** **Look for dead pixels** covers the chosen screen with red, green, blue and
  white, two seconds each: a dead pixel stays black in all of them, and a stuck pixel stays lit in a colour it
  does not match, so it shows against every field but its own. It shares the other checks' window and its
  ask-first rule.
- **No check shows a black field.** On an OLED black is the pixels switched off, so a black field shows nothing
  the other fields do not: dead pixels show against any bright one, and a stuck pixel shows against every field
  whose colour it does not match, which with the three primaries up is at least two of them. The one thing black
  alone would catch is a pixel stuck on in every subpixel at once, which is rare enough to not be worth a field.
- **A section for when a check finds something.** **If something is found** on the Screens tab says what to
  do about burn-in, banding or dead pixels for real: run the pixel-clean cycle first and check again, know which
  of the three it is and count dead pixels against the maker's published pixel policy, photograph it with the date
  and the serial, find the receipt and the warranty term, and remember a retailer's return window is usually
  quicker than an RMA. **Look up warranty and RMA** opens a web search for the maker's own support page for this
  screen's brand and model, because those pages move and differ by country - a saved link lands on a 404.

---

## 1.9.0 — 6 December 2026

### Added

- **It names the kind of OLED a screen is, where the maker's own sheet does.** A short table of models whose
  makers state the panel - ASUS's spec sheets and press notes, Dell's Alienware sheets - says WOLED or QD-OLED
  with the source written out; a matched word must be a whole word of the model, so one model cannot steal
  another's answer. A model nothing names stays 'an OLED', the report says the app will not guess which kind it
  is, and **Its panel is** now offers WOLED and QD-OLED answers of its own, kept per screen like the rest.
- **A greyscale banding test for WOLED panels.** **Check for greyscale banding** covers the chosen screen with
  grey fields from dark to light, two seconds each: on a WOLED, faint horizontal bands or patches in those
  fields are the banding to look for. It shares the burn-in check's window and its ask-first rule.
- **The Screens tab can look after the panel itself.** It counts how long each screen has been lit and says
  something at 250 hours, so the monitor's own pixel-clean cycle does not slip past unnoticed; **Reset lit hours**
  clears the count once the cycle has run. **Check my panel for burn-in** covers the chosen screen with white, grey
  and black for three seconds each - dark spots show on white, uneven patches on grey, spots stuck bright on black.
  It is a look, not a fix, and it asks before it starts.
- **It says which screen is which.** **Show screen numbers** puts each screen's own Windows number on that screen
  for a few seconds, so the drop-downs can be matched to the real screens. Nothing is changed; the windows close
  themselves.
- **It checks how Windows is driving each screen.** A new **Resolution and refresh** card says what the chosen
  screen is running at right now, against the most Windows can drive it at. The ceilings come from Windows' own
  list of modes for the screen, not from the monitor's data - one real OLED here does not even list its own
  resolution, so its data cannot be trusted for this.

### Changed

- **Wallpaper Engine's silence is reported as what it is.** Its `getWallpaper` answer is not handed to a program
  that asks on some builds - its own developers say so in public - so the health check now says that, and that the
  app falls back to `config.json` which can lag, instead of implying the app is broken. The program asked is the
  one matching the instance that is running, as Wallpaper Engine's own notes say. And the health check runs again
  every two minutes, so a problem taken while Wallpaper Engine was still starting stops saying so.

### Fixed

- **The header no longer cries problem when nothing is wrong.** The red pill was packed when the window was built
  and only unpacked after a problem had come and gone, so on a healthy session it stayed lit all session. It is
  packed only while something is actually wrong now, and the self-test checks that it stays out of the way.

---

## 1.8.0 — 5 December 2026

### Changed

- **Nine tabs are five, and the settings sit in two columns instead of one long stack.** The row is now
  **`Screensaver`**, **`Taskbar & looks`**, **`Screens`**, **`Stats`** and **`App`**: the wallpaper chooser and the
  while-black switches went into `Screensaver`, the Wallpaper Engine folder and the About card into `App`, and each
  page holds two columns of cards rather than one column you scroll down for a minute. Nothing was dropped — the same
  controls are all still there, only nearer each other.
- **The report is not somewhere you browse past any more.** `Details` is a button in the header now. A problem sends
  you there and picking any tab takes it away again, so the report reads where the settings were instead of opening a
  window on top of them.
- **Long explanations wait until you ask.** A card opens with its heading and its switches; the sentences about *why*
  a setting exists sit behind a **`Why?`** line inside the card, which opens them underneath and closes them again.
  Hover-only tooltips were the other option and were turned down: they cannot be read while you are looking at the
  setting they describe, and not at all from the keyboard.
- **Text wraps to the width it is really given.** Wrapping used to be worked out from the window's width, which is a
  guess as soon as a page is split into columns; it is measured from the page now. This is what makes two columns
  safe to ship: the self-test fails if a card wants more room than the column it was given, if a heading has to break
  onto a second line, if a table's last column drops under its own row, or if a page taller than the window gets a
  scrollbar too thin to see. It measures every page twice, once at Text size 100% and once at 140%.

### Added

- **The app finds out about new versions itself, and installs them.** GitHub cannot send anything to a program, so
  the program asks: twelve seconds after it starts, and about once a day after that. The old *address of a web page
  that lists the latest version* box is gone — it asked you to paste a URL, which nobody ever did.
- **What's new says what is new.** The notes on a GitHub release are written out of `CHANGELOG.md` when a version is
  published, so that window shows the same words as the changelog, with **Not now**, **Skip this version** (kept, so
  that version stops being mentioned) and a link to the release page. A version it has not mentioned before is
  announced with a Windows notification too, and the tray's right-click menu has the same two things on it.
- **Download and install does the whole thing.** It downloads the zip for Windows, checks its SHA-256 against the
  digest GitHub publishes for that file, unpacks it beside the program, then closes and hands the last step to a
  small script: wait for this process to be gone, move the old folder aside, move the new one into its place, start
  the program again, then delete the old folder and itself. If the new files will not move in, the old ones are put
  back and started, so a failed update leaves you with the program you already had. Every step is written to
  `update-log.txt` in the folder above, because by then this app is gone and cannot explain a failure to anybody.
- **A handover is believed only when the new version is the one actually running.** The next start compares its own
  version with what was promised and says which of the two it is — on the App tab and in the health check. The script
  cannot report to a program that is not running yet, so the app judges it instead of trusting it.
- **It refuses where it would be guessing.** No digest published for the file, no zip of the program in the release,
  or a program folder this copy may not write into (running from source has none) — the button stays greyed and the
  card names the reason. Your settings live in `%APPDATA%`, so no part of an update touches them, and asking about
  updates is a box you can untick.

### Fixed

- The page scrollbar was about five pixels wide, because in the `clam` theme the thickness comes from `arrowsize` and
  not from `width`. It is now as thick as the text, and its arrow buttons are painted the colour of the trough so
  they stop looking like something you have to hit.
- Sliders, entry boxes, drop-downs and text boxes were asking for Tk's own defaults to be left alone — a canvas asks
  for ten centimetres, an entry for thirty characters, a text box for eighty — which inflated every card that
  contained one and pushed two-column pages past the window. They ask for what they need now, and the rows that still
  could not fit were given a line of their own.

---

## 1.7.0 — 3 December 2026

### Added

- **Six more colour schemes, named after Japanese colours, and one list to pick them from.** The window came in
  dark or light; now the **Appearance tab has a `Theme` pick list**:
  - **`Sakura 桜 (blossom)`** — blossom pink on a plum-tinted dark;
  - **`Matcha 抹茶 (green tea)`** — the yellow-green of whisked tea, deliberately kept clear of the green that means
    *this is fine*;
  - **`Ai 藍 (indigo)`** — indigo, deeper and bluer than the plain dark theme's blue;
  - **`Kintsugi 金継ぎ (gold)`** — gold leaf on near-black, over warm grey cards;
  - **`Momiji 紅葉 (maple)`** — maple red-orange, where *bad* is pink rather than red and *warn* is gold rather than
    orange, so the three stay tellable apart;
  - **`Fuji 藤 (wisteria)`** — wisteria purple;
  - and the two that were already here keep their places at the top: **`Sumi 墨 (ink)`** (the old dark) and
    **`Paper 和紙 (light)`** (the old light).
- **The tray icon now shows what the app is doing, in the theme's colour, and its menu is worth opening.**
  - *What it looks like:* the same crescent moon, ringed and tinted with the chosen theme's accent, so the tray says
    which theme is on without you opening the window (Paper 和紙 gets a pale disc, because a dark one disappears
    against a pale taskbar). The drawing now also answers a second question: **watching** is a plain moon, **the
    screen is black** is the whole disc filled with the moon cut out of it, **paused or off schedule** is the same
    moon quietened towards the disc, and **something needs you** is drawn in the theme's *bad* colour.
  - *What it says:* hovering it gives one sentence — the state, minutes of snooze left, hours black today — and that
    sentence is also the first line of the right-click menu, where you cannot click it by mistake.
  - *What you can click:* the four waits **15 minutes / 30 minutes / 1 hour / 2 hours** and **End snooze now**
    (offered only while a snooze is actually running); `Test now` reads **`Revert now`** while the screen is black,
    because that is what clicking it would do; and ticks for the four switches people actually flip — *Turn the
    screensaver on*, *Make the taskbar background clear*, *Hide the taskbar (auto-hide)* and *Black out every
    screen*. Each one goes through the same handler as the control in the window, and each is ticked from what
    Windows and the app **really have now**, not what you last asked for: turn auto-hide off in Windows itself and
    the tray's tick follows within a few seconds.
  - `selftest.py` checks the drawings really are four different pictures, that the menu offers every switch, that
    its ticks match the saved settings, that the snooze wait can be ended and then is not offered, that a choice
    made in the menu reaches the main loop and is acted on, and that the auto-hide item asks Windows and then reports
    what Windows answers rather than what was hoped for.
- The status pill already took its colour from the theme; it is now asked for a new one the moment you pick a theme,
  rather than waiting for the next line of status. The tray keeps step on its own: the icon, its sentence and the
  menu's ticks are all re-read when any of them changes, and left alone otherwise, because Windows notices every new
  icon you hand the tray.
- All six new ones are dark on purpose: this app exists to rest an OLED panel, and a dark window is that idea one
  step further in.
- Every scheme is the same 13 colours (`bg`, `card`, `field`, `button`, `hover`, `stroke`, `trough`, `fg`, `muted`,
  `accent`, `accent_fg`, `good`, `warn`, `bad`), so nothing can be styled in one scheme and come out missing in
  another. `selftest.py` measures that instead of trusting it: that all schemes offer the same colour names, that
  ordinary text, the words on an accent-coloured button and the accent colour itself each clear a real contrast
  ratio in **all eight** schemes, that the eight tray icons really are eight different pictures, and that the state
  pill changes colour when the theme does. It also saves a picture of the pick list in every scheme so they can be
  compared side by side.
- `selftest.py` also drives the path that *Apply recommended settings* and *Reset to defaults* use, which had never
  been tested and fills in the theme list along with everything else.

### Changed

- **The `Dark mode` tick is gone — it is a `Theme` list now.** The first time 1.7.0 runs, your old answer is moved
  across (ticked → Sumi, unticked → Paper) and the log says so. `dark_mode` is still written to your settings file,
  as whatever the chosen scheme says it is, so anything reading that key still gets the truth.
- **`Apply recommended settings` no longer touches your colours.** It used to switch dark mode on: every scheme but
  Paper is dark already, so there was nothing to recommend, and snapping someone's chosen colours back to plain
  grey while they are trying to look after their panel would be rude. The list of recommended things now reads
  *This app is on a dark theme*.

---

## 1.6.0 — 3 December 2026

### Added

- **Windows' own screensaver is now noticed, and gets out of the way.** Windows starts its own screensaver on the
  same "nobody has touched anything" clock this app uses, and it draws on top of the black wallpaper: the panel goes
  back to showing a picture a few minutes after this app gave it a rest, and the screensavers that hold a still
  image, a logo or a clock in one corner are worse for an OLED than no screensaver at all. Nothing here saw that
  happen. Now:
  - the **Screensaver tab has a `Windows' own screensaver` card** that says, in one line, what the Windows settings
    actually hold: which screensaver, after how long, and whether an administrator's policy chose it. A switch left
    on with no screensaver chosen is reported as what it is — *nothing comes on top of the black screen* — instead
    of being counted as a problem;
  - **`Turn Windows' screensaver off`** writes the value the Settings panel writes, then reads it back, so the line
    says what Windows really has rather than what it was asked for. Refusing the write and putting it straight back
    are two different answers, and the app tells them apart and points at antivirus software for both;
  - what was there before is kept, so the button becomes **`Put Windows' screensaver back`** and returns the same
    screensaver on the same timer, right down to a setting that was never set at all. Uninstalling puts it back too;
  - the **health check gained a line for it**: `[WARN]` when a Windows screensaver will come on top of the black
    screen, `[OK]` when it will not;
  - a screensaver that an administrator's policy chose is named as such, and the button says why it cannot touch it.
- `selftest.py` closes a fourth door — it must not change your Windows screensaver setting — and checks that the
  health check and the new card both say something true about it.

### Fixed

- **`build_exe.bat` could not build twice in a row.** PyInstaller will not write into a `dist\OLED Screensaver`
  that already holds a build: it stopped with *"The output directory is not empty… use the -y option"*, so only the
  very first build on a machine ever worked. The script now replaces what is there, which is what building means.

---

## 1.5.0 — 3 December 2026

### Added

- **Every screen is now judged on its own, and the advice follows that.** Before, one *My screen is* answer was
  applied to all your monitors, so an OLED main screen dragged an LCD second screen along with it: the Display tab
  showed OLED care steps for a monitor that has no OLED panel to protect. Now each monitor is read separately, from
  what it reports about itself, and only the screens that need care get the steps:
  - the *Display* card has a **`This screen`** pick list; *Its panel is*, *Model number* and *Look up my manual* all
    work on the screen you pick there, and each screen keeps its own answers (stored against the monitor's own
    make-and-model code, so they survive a restart);
  - a line under those rows says **what this app read in that particular monitor and how it knows** — e.g.
    *What this app reads in MSI G272QPF E2: an LCD — its own HDR data says its darkest picture is 0.04 nits, which
    needs a backlight behind the panel - that is an LCD*;
  - the advice box prints each screen's own evidence, including the **darkest and brightest nits the monitor's HDR
    data claims**, so the judgement can be checked rather than trusted; a screen the app reads as an LCD is told so
    plainly (*no OLED care needed*), and each maker's menu steps are printed once, for the brands that need them;
  - Details and the health check gained **`Panels: Display 1 (…) = LCD (reason); Display 2 (…) = OLED (reason)`**.
- **A model number you type now belongs to one screen.** It used to be one box for the whole tab, so after you
  switched to another monitor the previous screen's model number went on describing it. Typing is stored per screen
  and the box refills when you pick a different one. A number left over from an older version is moved onto the
  screen it was aimed at the first time 1.5.0 runs.

### Changed

- How a panel is recognised, in order: the monitor's own name saying OLED, the model being one of the known OLED
  models (LG's list gained the UltraFine OLED Pro and matches its `…95…` OLED numbering), the maker's OLED naming
  pattern, then the **darkest picture the monitor claims it can show** — at most 0.001 nits means an OLED panel,
  0.01 nits or more means a backlight. Small figures are written out honestly (`0.00007 nits`, not `0.0001`).
- Your own *Its panel is* answer still wins when it disagrees with the data, but the app says so: *you said it is an
  OLED, and this app follows you, although its data says an LCD*.
- The general OLED tips gained the warnings that matter most: a short clean daily is fine while the hour-long refresh
  is only for when the monitor asks (about every 1,500–2,000 hours), and a refresh must never be interrupted by
  cutting power. It also names the makers' own PC programs for the same settings.

---

## 1.4.0 — 3 December 2026

### Added

- **The app now hears what Windows is doing to your session.** A window that is never shown — off screen, a tool
  window, nothing to click, because Windows only sends these notices to a window — listens for **screen locked,
  screen unlocked, going to sleep, waking up, and screens being added or removed**, and reacts straight away
  instead of on the next round of the timer:
  - *wake or unlock*: the black screen and the fade overlay are stopped (the desktop is coming back anyway), the
    taskbar look is re-applied immediately, and the see-through reference is re-measured, since the picture behind
    the bar is a different one after a sleep;
  - *lock*: anything the app put on your screen is put back — a black screen behind a lock screen does nothing —
    and while locked it says *Screen is locked — nothing to protect yet* instead of firing;
  - *a screen coming or going*: monitor lists, the which-screens-go-black choices and the panel report are re-read,
    and the taskbar is treated as untouched, because a bar that moved to a new screen is one the effect was never
    put on.
  The state is cross-checked against the desktop your keyboard and mouse actually go to, so a missed notice cannot
  leave the app waiting for an unlock that already happened. Only a desktop Windows itself names `Winlogon` counts
  as locked.
- Details now shows **`Windows events this session: displays 1, lock 1, resume 1, unlock 2`**, the desktop the
  input is going to, and a health check line — *Watches Windows locking, sleeping and screen changes* — which says
  so if the listening window could not be made.
- **`selftest.py`**, for anyone who builds the app: it drives every tab, both themes and two text sizes from a
  throw-away copy of the program in your temp folder, checks that no tab builds itself empty, that the themes
  recolour everything, that the text-size setting grows the window, and that all five Windows notices are handled.
  It closes the doors into Windows (autostart, taskbar, desktop icons) before it starts, so it cannot touch your
  desktop. Exit code 0 means it passed. `python selftest.py`, or `--quick` to skip the pictures.

### Changed

- **The program is built and installed as a folder, like other programs.** `build_exe.bat` produces
  `dist\OLED Screensaver\` — the .exe plus the `_internal` folder it reads — and `Install.bat` copies that folder to
  `%LocalAppData%\Programs\OLED Screensaver`. A single-file .exe unpacks itself into `%TEMP%` on every start and
  then writes a start-with-Windows entry, which is exactly the pair antivirus heuristics are written to catch; it
  also meant a new path every build, which no allow-list can name. A folder install keeps one path forever, starts
  without unpacking, and is one process instead of two.
- **The Start Menu entry is a link to the program instead of a script-made shortcut.** The old code handed a
  throw-away VBScript to `wscript.exe` — classic malware behaviour, and antivirus software holds the process, which
  hung the app for half a minute on install. Windows' own shortcut object was tried as well: every call to it works
  except "set the target path", which faults inside Windows' control-flow guard when called from Python. What works
  is an NTFS hard link — a second name for the same .exe, in the Start Menu folder. Nothing is spawned, no extra
  packages, and it carries the program's own icon. It cannot pass arguments, so clicking it opens the window, while
  the start-with-Windows entry passes `--minimized` through the registry.
- Installing **moves your start-with-Windows entry** to the installed copy instead of leaving it pointing at the
  folder the installer was run from, and Settings → Apps now reports the real version and install folder.
- Start with Windows is **one thing now: the value in your Run key.** The three paths this app can run from (the
  `.py`, a loose `.exe`, the installed `.exe`) recognise each other's entry, so running one copy cannot delete
  another's. If that value holds a command that is not from this app, the health check names it instead of calling
  it ours. A leftover Startup-folder script or shortcut from an older version is cleared away, and the log says what
  went.

### Fixed

- The taskbar could sit visibly solid for up to ten seconds after the PC woke or you unlocked the screen, because
  nothing noticed the wake until the keep-alive timer happened to measure the bar.
- The screensaver could fire on a **locked** screen: Windows shows its own screen then, and the app's black screen
  waited behind it to be restored at your next keypress.
- The install message reports the folder it installed into, and says plainly when no Start Menu entry could be made
  rather than promising one that is not there.

### Known

- Windows may refuse the start-with-Windows entry (`Access denied`) for a program it does not know. That is an
  antivirus autostart rule, not a problem with this program: it refuses it from the old single-file exe and the new
  installed folder alike. The app says so in the App tab, the log and the health check, and does not try to sneak
  around it. Allowing the program is the fix; the path to allow is now stable across updates.
- From a process started as a service or by another program, Windows will not disclose the input desktop, so
  Details may read `(not your session)`; the lock state then comes from the notifications alone.

---

## 1.3.0 — 2 December 2026

The interface redesign. Tab names and their order did not move.

### Added

- One colour table per theme (background, card, field, button, hover, stroke, trough, text, muted, accent, good,
  warning, bad) — every colour in the window comes from there, so dark and light stay coherent, and the title bar
  follows.
- A checkbox drawn here: a rounded box with a check mark, hover brightening, focus ring, Space or Enter to tick.
  Tk's own indicator was an asterisk in a box.
- **Scrolling pages**: every tab scrolls, with a scrollbar that only appears when the content is taller than the
  window, which is why the window stayed a normal size instead of growing past 1000 px. The wheel scrolls the page
  you are on, and moves between tabs when the pointer is over the row of tabs.
- The coloured **status pill** in the header: Watching, Paused, Snoozed, Screen black, Display off, Off schedule,
  Testing, Fading, Off, Needs setup, Problem.
- A small **`Saved`** note after settings are written, which disappears by itself. Settings were already saved the
  moment you changed them — now you can see it happen.
- Long sentences **re-wrap when you drag the window edge** instead of leaving a column of air beside them.
- **Esc hides the window**, the same as the X. Enter applies what you typed in a text field; Ctrl+Enter saves the
  programs dialog. About shows the exact path of your settings file.

### Changed

- Every screen rebuilt as cards with a heading and a plain-language note; buttons flat with hover, pressed and
  disabled states (disabled keeps its fill, so it still reads as a button); drop-downs, fields, spin boxes and
  scrollbars given hairline borders and an accent focus ring.
- **Text size (70–200 %)** now scales the whole interface — tabs and buttons included — and the window grows to
  suit. It previously left tabs and buttons at the old size, so 140 % cut the tab labels off.
- The wallpaper picker: search box with a tooltip, a shorter list, and clearer names — "Go back to whatever was
  on" rather than "Automatic". The App and About tabs were re-balanced (App = Wallpaper Engine + this PC;
  About = settings file + updates), and the Wallpaper Engine box shows the folder the app found instead of
  sitting empty.

### Fixed

- The Wallpaper, Stats, Display and Details pages could fill themselves in empty: the tab-identity check pointed at
  the frame inside the page rather than the page.
- An error in the status-to-pill table took down the main loop each second, and swallowed the real message from the
  log.
- A slider showed no number until you dragged it; changing the text size could leave the window smaller than the
  new fonts needed; at extreme text sizes the window could ask for a minimum larger than the screen, so the minimum
  is now capped and the pages scroll.

### Removed

- The start-up shortcut route through `wscript.exe`: antivirus software held the process for half a minute and hung
  the app on launch while it waited.

---

## 1.2.3 — 2 December 2026

- **Start with Windows became a value in your own Run key**, no longer an `IdleBlack.vbs` script in the Startup
  folder. Antivirus software treats a `.vbs` there as malware and removes it, which quietly switched autostart off
  after every update reboot.
- A copy only deletes a start-up entry that points at itself, so running the `.py` while the `.exe` is installed
  cannot switch the other copy's autostart off, and a packaged `.exe` re-registers itself at launch so a rebuild
  keeps its own entry.

---

## 1.1.0 → 1.2.2 — 27 November to 2 December 2026

Five builds, not individually recorded. What arrived across them, as a whole:

- **The Display tab**: monitors read from Windows (EDID), brand and model matched from vendor IDs and model-number
  patterns, panel type classified, and **burn-in advice for your specific model** written up from the makers' own
  manuals and support pages — including the on-screen-menu options a monitor has for panel care, and its presence
  sensor where it reports one. Plus a "recommended settings" button that sets sensible values for the monitors
  found, and a warning that the manual for your exact model outranks the app.
- **Which screens go black**, chosen per screen rather than all-or-none, with Wallpaper Engine's screen numbering
  matched against Windows' — and if Wallpaper Engine does not list the screen you picked, the app says so and still
  blacks that screen instead of quietly blacking the first one.
- **The taskbar transparency work made honest.** The app stopped trusting the Windows call that reports success and
  started measuring the bar: it reads the strip of wallpaper above the bar with the effect off and on, three times
  each, and words its verdict for the layers you have on. A keep-alive relearns what "see-through here" measures
  every ten minutes (the wallpaper behind the bar drifts), takes the lower of two readings before acting, and
  notices when Windows has built a new taskbar window and re-applies to that one. The clear-background and
  whole-bar-fade layers now stack instead of excluding each other, and the tint slider goes down to 0.
- First versions of the flat slider, tooltips, card styling and font picking that 1.3.0 finished, and of the header
  status line.

---

## 1.0.0 — 24 November 2026

The core, which has not changed shape since: the screen goes black through **Wallpaper Engine** after a set time
without input, and whatever was showing comes back when you touch the mouse.

- While black: windows minimised, desktop icons and the taskbar hidden, the display switched off a few minutes
  later. Pauses for games, fullscreen video and calls (microphone or camera in use), or for programs you list.
  Gradual fade option, a schedule, snooze, and *Test now* which reverts by itself.
- Remembers what was showing and restores it, including after a crash while black; keeps a wallpaper picker from
  Wallpaper Engine's own library, and watches what it is showing.
- Tray icon (open, snooze an hour, test, quit), start with Windows, install into your programs folder with a Start
  menu entry and an uninstaller that puts back what it changed, statistics of hours black versus on, export and
  import of settings, a health check, dark mode and text-size scaling.

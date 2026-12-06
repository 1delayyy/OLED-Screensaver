"""Creates oled.ico - the icon as shipped - from the shared art in icon_art.py, with the default palette.
build_exe.bat runs this before building the .exe; the running app draws its own per-theme icons from the same
module, so the two can never drift apart."""
from pathlib import Path

import icon_art

if __name__ == "__main__":
    target = Path(__file__).resolve().parent / "oled.ico"
    icon_art.build_ico(target, icon_art.DEFAULT_PALETTE)
    print(f"Created {target} ({target.stat().st_size} bytes)")
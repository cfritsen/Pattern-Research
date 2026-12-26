"""Makes packaging/app.ico from the same drawing the tray icon uses (scripts/viewer_tray.make_icon_image), so the
tray, the taskbar, the window, the shortcuts and the installer all show one icon (owner, 2026-12-24).
Run by build.ps1 before PyInstaller:  .venv\\Scripts\\python.exe packaging\\make_icon.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from viewer_tray import make_icon_image          # noqa: E402

SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def main(out: Path | None = None) -> Path:
    out = out or Path(__file__).resolve().parent / "app.ico"
    make_icon_image(256).save(out, format="ICO", sizes=SIZES)
    return out


if __name__ == "__main__":
    print(f"Wrote {main()}")

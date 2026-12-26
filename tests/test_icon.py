import subprocess
import sys
from pathlib import Path
from PIL import Image


def test_icon_has_every_size(tmp_path):
    sys.path.insert(0, "packaging")
    import make_icon
    out = make_icon.main(tmp_path / "app.ico")
    img = Image.open(out)
    assert {(s[0], s[1]) for s in img.info["sizes"]} >= {(16, 16), (32, 32), (48, 48), (256, 256)}

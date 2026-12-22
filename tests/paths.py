# SPDX-License-Identifier: GPL-2.0-only
"""Where the tests find things. PL_WORK is filled by tools/setup.sh and tools/build.sh."""
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGE = REPO / "package"
WORK = Path(os.environ.get("PL_WORK", Path.home() / ".cache/plenue-l-jeteffect"))
APP = WORK / "app/EmflashApp"
ROOT = WORK / "root"
QEMU = os.environ.get("PL_QEMU") or shutil.which("qemu-arm-static") or "qemu-arm-static"
sys.path.insert(0, str(WORK / "py"))        # pip install --target, see tools/setup.sh

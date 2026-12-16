# -*- coding: utf-8 -*-
"""Launch the real VisionFlow GUI against isolated data/icon directories."""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if len(sys.argv) != 3:
    raise SystemExit("usage: run_isolated_visionflow.py <data_dir> <icon_dir>")

os.environ["VF_DATA_DIR"] = os.path.abspath(sys.argv[1])
os.environ["VF_ICON_DIR"] = os.path.abspath(sys.argv[2])

import gui_pyside6  # noqa: E402

raise SystemExit(gui_pyside6.main())

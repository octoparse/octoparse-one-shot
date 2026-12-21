#!/usr/bin/env python3
"""Run the bundled CLI without installing the package."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from octoparse_one_shot.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())

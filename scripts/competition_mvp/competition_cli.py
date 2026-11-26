"""Competition MVP launcher. Always loads THIS repository's src (path derived, nothing hard-coded).

Usage: python scripts/competition_mvp/competition_cli.py <subcommand> ...
Subcommands: competition-candidates / -prepare / -plan / -preflight / -run / -stop / -report, policy-register, ...
"""

import sys
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
import brag  # noqa: E402

if Path(brag.__file__).resolve() != (ROOT / "src" / "brag" / "__init__.py").resolve():
    raise SystemExit("Unexpected brag package path (another install shadows this repo)")
from brag.evaluate.lab.cli import main  # noqa: E402

raise SystemExit(main(sys.argv[1:]))

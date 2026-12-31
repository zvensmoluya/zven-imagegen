"""Import the same sibling modules as the standalone skill entry point."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "zven-imagegen" / "scripts"))

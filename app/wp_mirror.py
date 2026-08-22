"""wp_mirror CLI: status | shot | record | serve | mirror | fake | mcp | selftest

(PLAN.md contract name; implementation lives in wpmirror.cli)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from wpmirror.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

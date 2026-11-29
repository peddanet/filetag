"""``python -m filetag``: the controller command line (used by the live update)."""
import sys

from filetag.core.cli import main

if __name__ == "__main__":
    sys.exit(main())

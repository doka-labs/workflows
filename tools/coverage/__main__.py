"""Command line of the coverage gate as a package: `python3 -m tools.coverage`.

The package form can import the other tools, which reading the base branch and
writing evidence need; `python3 tools/coverage/coverage.py` still runs the gate
alone.
"""

from tools.coverage.coverage import main

if __name__ == "__main__":
    raise SystemExit(main())

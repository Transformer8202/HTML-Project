#!/usr/bin/env python3
"""Launch NUGE; the core entry point installs free-mode hooks exactly once."""
from __future__ import annotations

import nuge_tool


def main() -> int:
    return nuge_tool.main()


if __name__ == "__main__":
    raise SystemExit(main())

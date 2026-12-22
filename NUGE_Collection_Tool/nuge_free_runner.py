#!/usr/bin/env python3
"""Launch NUGE with the no-cost defaults installed before the menu starts."""
from __future__ import annotations

import nuge_tool
from nuge_free_mode import install


def main() -> int:
    install(nuge_tool)
    return nuge_tool.main()


if __name__ == "__main__":
    raise SystemExit(main())

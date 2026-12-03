# -*- coding: utf-8 -*-
"""兼容入口：允许 `python -m lan_toolkit ...`（等价于 `python -m lantool ...`）。

真正的实现都在 lantool 包里，这里只是一行转发。
"""

import sys

from lantool.__main__ import main

if __name__ == "__main__":
    sys.exit(main())

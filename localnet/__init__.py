# -*- coding: utf-8 -*-
"""localnet-kit —— 纯标准库实现的局域网工具集。

四个能力：
    info      查看本机网卡 / 地址 / 掩码 / MAC / 默认路由
    discover  发现局域网内存活主机
    scan      端口扫描
    share     把某个目录通过 HTTP 分享到局域网

本文件只放公共的输出辅助：颜色、中英文对齐表格、JSON 打印。
"""

import json
import os
import sys
import unicodedata

__version__ = "1.0.0"

__all__ = [
    "C", "supports_color", "disable_color", "paint", "say", "warn", "fail",
    "display_width", "pad", "print_table", "emit_json", "rule", "human_ms",
    "die",
]

# ---------------------------------------------------------------- 颜色

_COLOR = {"on": None}

RESET = "\033[0m"

# 语义色号（ANSI SGR）
C = {
    "title": "1;36",   # 标题
    "head": "1;37",    # 表头
    "ok": "32",        # 成功 / 开放
    "warn": "33",      # 警告 / 过滤
    "err": "31",       # 错误
    "dim": "2",        # 次要信息
    "accent": "36",    # 强调
    "hi": "1;33",      # 高亮
}


def supports_color(stream=None):
    """判断当前 stdout 是否值得输出 ANSI 转义。"""
    if _COLOR["on"] is not None:
        return _COLOR["on"]
    stream = stream or sys.stdout
    if os.environ.get("NO_COLOR"):
        _COLOR["on"] = False
        return False
    try:
        if not stream.isatty():
            _COLOR["on"] = False
            return False
    except Exception:
        _COLOR["on"] = False
        return False
    if os.name == "nt":
        # Windows 10+ 的 conhost 需要先跑一次空命令才认 VT100 序列
        try:
            os.system("")
        except Exception:
            pass
    _COLOR["on"] = True
    return True


def disable_color():
    """强制关闭颜色（--no-color 用）。"""
    _COLOR["on"] = False


def paint(text, code):
    """给文本上色；不支持颜色时原样返回。"""
    if not code or not supports_color():
        return text
    return "\033[%sm%s%s" % (code, text, RESET)


# ---------------------------------------------------------------- 输出

def say(msg=""):
    print(msg)


def warn(msg):
    print(paint("[!] ", C["warn"]) + msg)


def fail(msg):
    print(paint("[x] ", C["err"]) + msg)


def die(msg, code=1):
    fail(msg)
    raise SystemExit(code)


def rule(char="-", width=64):
    print(paint(char * width, C["dim"]))


def emit_json(obj):
    """--json 输出：UTF-8 中文不转义，缩进 2。"""
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def human_ms(value):
    """把毫秒数变成人看的字符串。"""
    if value is None:
        return "-"
    try:
        v = float(value)
    except Exception:
        return "-"
    if v < 1:
        return "%.2fms" % v
    if v < 1000:
        return "%.1fms" % v
    return "%.2fs" % (v / 1000.0)


# ---------------------------------------------------------------- 表格

def display_width(text):
    """按终端显示宽度算长度：CJK 全角算 2，组合字符算 0。"""
    width = 0
    for ch in text:
        if unicodedata.combining(ch):
            continue
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def pad(text, width, align="l"):
    """按显示宽度补空格。"""
    gap = width - display_width(text)
    if gap <= 0:
        return text
    if align == "r":
        return " " * gap + text
    if align == "c":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def _cell(value):
    """单元格允许是 str 或 (str, 色号)。"""
    if isinstance(value, tuple) and len(value) == 2:
        return value[0], value[1]
    return str(value), None


def print_table(headers, rows, aligns=None, indent=""):
    """打印对齐表格；中英文混排不会错位。

    headers: 表头字符串列表
    rows:    每行是列表，元素可为 str 或 (str, 色号)
    aligns:  每列 'l' / 'r' / 'c'，默认全左对齐
    """
    if not headers:
        return
    ncol = len(headers)
    aligns = list(aligns or [])
    while len(aligns) < ncol:
        aligns.append("l")

    raw_rows = []
    for row in rows:
        cells = [_cell(v) for v in row]
        while len(cells) < ncol:
            cells.append(("", None))
        raw_rows.append(cells[:ncol])

    widths = [display_width(str(h)) for h in headers]
    for cells in raw_rows:
        for i, (text, _code) in enumerate(cells):
            widths[i] = max(widths[i], display_width(text))

    sep = indent + "+" + "+".join("-" * (w + 2) for w in widths) + "+"
    print(paint(sep, C["dim"]))

    head = indent + "| " + " | ".join(
        paint(pad(str(h), widths[i], aligns[i]), C["head"]) for i, h in enumerate(headers)
    ) + " |"
    print(head)
    print(paint(sep, C["dim"]))

    for cells in raw_rows:
        parts = []
        for i, (text, code) in enumerate(cells):
            parts.append(paint(pad(text, widths[i], aligns[i]), code) if code
                         else pad(text, widths[i], aligns[i]))
        print(indent + "| " + " | ".join(parts) + " |")

    print(paint(sep, C["dim"]))

# -*- coding: utf-8 -*-
"""端口扫描：多线程 connect 扫描 + 开放/关闭/过滤分组 + 可选 banner。

端口语法：
    80
    1-1000
    80,443,3306
    1-1000,3306,8080

状态判定：
    开放    connect_ex == 0
    关闭    连接被拒绝（Windows 10061 / Linux 111）
    过滤    超时或主机不可达（被防火墙 DROP）
"""

import math
import socket
import time
from concurrent.futures import ThreadPoolExecutor

from . import C, emit_json, human_ms, paint, print_table, say, warn
from .discover import _Progress as Progress

MAX_PORTS = 65535

# 连接被拒绝的错误码：Linux ECONNREFUSED=111，Windows WSAECONNREFUSED=10061
_REFUSED = {111, 10061}
# 主机/网络不可达：EHOSTUNREACH=113, WSAEHOSTUNREACH=10065, ENETUNREACH=101
_UNREACH = {113, 10065, 101, 10051, 10050}


def parse_ports(spec):
    """把端口表达式解析成升序去重列表。"""
    if isinstance(spec, (list, tuple, set)):
        return sorted({int(p) for p in spec})

    ports = set()
    for chunk in str(spec).replace(" ", "").split(","):
        if not chunk:
            continue
        if "-" in chunk:
            head, _, tail = chunk.partition("-")
            try:
                start, end = int(head), int(tail)
            except ValueError:
                raise ValueError("端口区间写错了: %s" % chunk)
            if start > end:
                start, end = end, start
            if start < 1 or end > MAX_PORTS:
                raise ValueError("端口超出 1-65535: %s" % chunk)
            ports.update(range(start, end + 1))
        else:
            try:
                port = int(chunk)
            except ValueError:
                raise ValueError("端口不是数字: %s" % chunk)
            if not 1 <= port <= MAX_PORTS:
                raise ValueError("端口超出 1-65535: %s" % chunk)
            ports.add(port)

    if not ports:
        raise ValueError("没有解析出任何端口")
    return sorted(ports)


def _classify(rc):
    if rc == 0:
        return "open"
    if rc in _REFUSED:
        return "closed"
    return "filtered"


def grab_banner(ip, port, timeout):
    """连上后抓前 256 字节。拿不到就返回 None。"""
    data = b""
    try:
        sock = socket.create_connection((ip, port), timeout=timeout)
    except OSError:
        return None

    try:
        sock.settimeout(timeout)
        try:
            data = sock.recv(256)
        except (socket.timeout, OSError):
            data = b""
        if not data and port in (80, 443, 8000, 8080, 8888):
            # HTTP 类服务通常要你先开口
            try:
                sock.sendall(b"HEAD / HTTP/1.0\r\nHost: %s\r\n\r\n" % ip.encode())
                data = sock.recv(256)
            except (socket.timeout, OSError):
                data = b""
    finally:
        try:
            sock.close()
        except OSError:
            pass

    if not data:
        return None

    text = data.decode("latin-1", "replace")
    for line in text.splitlines():
        line = "".join(ch if 32 <= ord(ch) < 127 else " " for ch in line).strip()
        if line:
            return line[:100]
    return None


def scan_port(ip, port, timeout, want_banner=False):
    """扫一个 (ip, port)。"""
    started = time.perf_counter()
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        rc = sock.connect_ex((ip, port))
    except OSError:
        rc = -1
    finally:
        try:
            sock.close()
        except OSError:
            pass

    state = _classify(rc)
    item = {
        "port": port,
        "state": state,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }
    if state == "open" and want_banner:
        item["banner"] = grab_banner(ip, port, max(timeout, 0.3))
    return item


def scan_host(ip, ports, workers, timeout, want_banner, progress=True):
    started = time.perf_counter()
    items = []
    prog = Progress(len(ports), enabled=progress) if progress else None

    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(ports)))) as pool:
        futures = [pool.submit(scan_port, ip, p, timeout, want_banner) for p in ports]
        for fut in futures:
            items.append(fut.result())
            if prog:
                prog.tick()
    if prog:
        prog.done_line()

    grouped = {"open": [], "closed": [], "filtered": []}
    for item in items:
        grouped[item["state"]].append(item)
    for key in grouped:
        grouped[key].sort(key=lambda x: x["port"])

    return {
        "target": ip,
        "ports_total": len(ports),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "open": grouped["open"],
        "closed": [x["port"] for x in grouped["closed"]],
        "filtered": [x["port"] for x in grouped["filtered"]],
    }


def _short_ports(ports, limit=40):
    """端口列表太长时截断显示。"""
    if len(ports) <= limit:
        return ",".join(str(p) for p in ports)
    head = ",".join(str(p) for p in ports[:limit])
    return "%s ... 共 %d 个" % (head, len(ports))


def run(targets, ports, workers=100, timeout=0.5, want_banner=False,
        as_json=False, progress=True, quiet_empty=True):
    targets = list(targets)
    total_ports = len(ports)
    worst = math.ceil(total_ports / max(1, workers)) * timeout * len(targets)

    if not as_json:
        say(paint("端口扫描", C["title"]))
        say(paint("目标 %d 个 × 端口 %d 个，并发 %d，超时 %.2fs，最坏约 %.1fs"
                  % (len(targets), total_ports, workers, timeout, worst), C["dim"]))
        say(paint("端口: %s" % _short_ports(ports, 60), C["dim"]))
        say()

    reports = []
    for ip in targets:
        report = scan_host(ip, ports, workers, timeout, want_banner,
                           progress and not as_json)
        reports.append(report)
        if as_json:
            continue
        _render_host(report, quiet_empty)

    if as_json:
        emit_json({
            "task": "scan",
            "workers": workers,
            "timeout": timeout,
            "banner": bool(want_banner),
            "targets": reports,
        })
        return 0

    opened = sum(len(r["open"]) for r in reports)
    say()
    say("%s %d 个目标共发现 %d 个开放端口。"
        % (paint("完成", C["ok"]), len(reports), opened))
    return 0


def _render_host(report, quiet_empty=True):
    ip = report["target"]
    open_ports = report["open"]
    say(paint("目标 %s" % ip, C["hi"])
        + paint("  (%.2fs, 端口 %d 个)" % (report["elapsed_ms"] / 1000.0,
                                           report["ports_total"]), C["dim"]))

    if open_ports:
        rows = []
        for item in open_ports:
            rows.append([
                str(item["port"]),
                paint("open", C["ok"]),
                human_ms(item["elapsed_ms"]),
                item.get("banner") or "-",
            ])
        print_table(["端口", "状态", "耗时", "Banner"], rows,
                    aligns=["r", "l", "r", "l"])
    elif quiet_empty:
        say(paint("  没有开放端口", C["warn"]))

    if report["closed"]:
        say(paint("  关闭: ", C["dim"]) + _short_ports(report["closed"]))
    if report["filtered"]:
        say(paint("  过滤: ", C["warn"]) + _short_ports(report["filtered"]))
    say()

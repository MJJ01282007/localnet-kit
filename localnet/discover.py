# -*- coding: utf-8 -*-
"""局域网存活主机发现。

思路：拿到本机各网卡的 IPv4 网段 -> 展开成主机列表 -> 多线程 TCP connect
探测常见端口。ICMP 在 Windows 上要管理员权限、也常被防火墙吞掉，所以这里
统一用 TCP connect 判活（connect_ex 返回 0 就算活）。

用法要点：
    discover                    # 自动用本机所有私有网段（/24）
    discover 192.168.1.0/24
    discover 192.168.1.10-60
    discover 10.0.0.5           # 单个地址
"""

import ipaddress
import math
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from . import C, emit_json, human_ms, paint, print_table, say, warn

# 判活端口：覆盖 Web / SSH / SMB / RDP，再补几个家庭 NAS 常见口
DEFAULT_PORTS = [80, 443, 22, 445, 3389, 8000, 8080, 5000]

MAX_HOSTS = 4096  # 超过这个数要 --force，防止手滑扫大段

_PRIVATE_OK = ("192.168.", "10.", "172.", "127.", "169.254.")


# ---------------------------------------------------------------- 目标解析

def parse_targets(spec):
    """把 CIDR / 单 IP / 区间 解析成 IP 列表。

    支持：
        192.168.1.0/24
        192.168.1.10
        192.168.1.10-60
        192.168.1.1,192.168.1.2
    """
    out = []
    for chunk in str(spec).replace(";", ",").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue

        if "/" in chunk:
            net = ipaddress.ip_network(chunk, strict=False)
            if net.version != 4:
                raise ValueError("只支持 IPv4 网段: %s" % chunk)
            if net.prefixlen >= 31:
                out.extend(str(ip) for ip in net)
            else:
                out.extend(str(ip) for ip in net.hosts())
            continue

        if "-" in chunk:
            head, _, tail = chunk.partition("-")
            head = head.strip()
            tail = tail.strip()
            base = ipaddress.IPv4Address(head)
            if tail.isdigit():
                # 简写形式 192.168.1.10-60：只替换最后一段
                last = int(tail)
                prefix = head.rsplit(".", 1)[0]
                start = int(head.rsplit(".", 1)[1])
                if last < start:
                    start, last = last, start
                for i in range(start, last + 1):
                    if 0 <= i <= 255:
                        out.append("%s.%d" % (prefix, i))
            else:
                end = int(ipaddress.IPv4Address(tail))
                start = int(base)
                if end < start:
                    start, end = end, start
                for i in range(start, end + 1):
                    out.append(str(ipaddress.IPv4Address(i)))
            continue

        out.append(str(ipaddress.IPv4Address(chunk)))

    # 去重保序
    seen, uniq = set(), []
    for ip in out:
        if ip not in seen:
            seen.add(ip)
            uniq.append(ip)
    return uniq


def local_networks(prefix_limit=24):
    """从本机网卡拿到私有 IPv4 网段，统一收敛到 /24（或更小的原有前缀）。"""
    from . import netinfo

    data = netinfo.collect()
    nets = []
    for rec in data.get("interfaces", []):
        if rec["kind"] != "IPv4" or not rec.get("network"):
            continue
        if not rec["address"].startswith(_PRIVATE_OK):
            continue
        if rec["address"].startswith("127.") or rec["address"].startswith("169.254."):
            continue
        try:
            net = ipaddress.ip_network(rec["network"], strict=False)
        except Exception:
            continue
        if net.prefixlen < prefix_limit:
            net = ipaddress.ip_network("%s/%d" % (net.network_address, prefix_limit),
                                       strict=False)
        nets.append(net)

    uniq, seen = [], set()
    for net in nets:
        if str(net) in seen:
            continue
        seen.add(str(net))
        uniq.append(net)
    return uniq


def targets_from_networks(nets):
    out = []
    for net in nets:
        if net.prefixlen >= 31:
            out.extend(str(ip) for ip in net)
        else:
            out.extend(str(ip) for ip in net.hosts())
    return out


# ---------------------------------------------------------------- 探活

def probe_host(ip, ports, timeout):
    """TCP connect 探活，命中第一个开放端口就返回。"""
    started = time.perf_counter()
    for port in ports:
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
        if rc == 0:
            return {
                "address": ip,
                "alive": True,
                "port": port,
                "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
            }
    return {
        "address": ip,
        "alive": False,
        "port": None,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
    }


class _Progress(object):
    """简易进度条：TTY 下原地刷新，非 TTY 每 10% 打一行。"""

    def __init__(self, total, enabled=True):
        self.total = max(1, total)
        self.done = 0
        self.enabled = bool(enabled)
        self.tty = self.enabled and getattr(sys.stdout, "isatty", lambda: False)()
        self.step = max(1, int(self.total / 10))

    def tick(self):
        if not self.enabled:
            return
        self.done += 1
        if self.tty:
            pct = self.done * 100.0 / self.total
            width = 24
            filled = int(width * self.done / self.total)
            bar = "#" * filled + "." * (width - filled)
            sys.stdout.write("\r  [%s] %5.1f%%  %d/%d" % (bar, pct, self.done, self.total))
            sys.stdout.flush()
        elif self.done % self.step == 0 or self.done == self.total:
            sys.stdout.write("  进度 %d/%d\n" % (self.done, self.total))
            sys.stdout.flush()

    def done_line(self):
        if self.tty:
            sys.stdout.write("\r" + " " * 60 + "\r")
            sys.stdout.flush()


def estimate(count, ports, workers, timeout):
    batches = math.ceil(count / max(1, workers))
    worst = batches * len(ports) * timeout
    return worst


def run(targets, ports=None, workers=100, timeout=0.5, show_all=False,
        as_json=False, progress=True):
    ports = list(ports or DEFAULT_PORTS)
    targets = list(targets)
    total = len(targets)

    if total == 0:
        warn("没有目标。可以显式给一个网段，例如: localnet discover 192.168.1.0/24")
        return 1

    if not as_json:
        worst = estimate(total, ports, workers, timeout)
        say(paint("局域网存活探测", C["title"]))
        say(paint("目标 %d 个 × 判活端口 %d 个，并发 %d，单次超时 %.2fs，最坏约 %.1fs"
                  % (total, len(ports), workers, timeout, worst), C["dim"]))
        say(paint("端口: %s" % ",".join(str(p) for p in ports), C["dim"]))
        say()

    started = time.perf_counter()
    results = []
    prog = _Progress(total, enabled=progress and not as_json)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(probe_host, ip, ports, timeout) for ip in targets]
        for fut in futures:
            results.append(fut.result())
            prog.tick()
    prog.done_line()

    elapsed = time.perf_counter() - started
    alive = [r for r in results if r["alive"]]

    if as_json:
        emit_json({
            "task": "discover",
            "targets": total,
            "ports": ports,
            "workers": workers,
            "timeout": timeout,
            "elapsed_ms": round(elapsed * 1000, 2),
            "alive_count": len(alive),
            "hosts": results if show_all else alive,
        })
        return 0

    rows = []
    shown = results if show_all else alive
    for rec in shown:
        if rec["alive"]:
            rows.append([
                paint(rec["address"], C["hi"]),
                paint("在线", C["ok"]),
                str(rec["port"]),
                human_ms(rec["elapsed_ms"]),
            ])
        else:
            rows.append([
                rec["address"],
                paint("无响应", C["dim"]),
                "-",
                human_ms(rec["elapsed_ms"]),
            ])

    if rows:
        print_table(["地址", "状态", "开放端口", "耗时"], rows,
                    aligns=["l", "l", "r", "r"])
    else:
        warn("一个都没探到。可能对方全开了防火墙，或者网段不对。")

    say()
    say("%s 共 %d 个目标，存活 %d 个，用时 %.1fs"
        % (paint("完成", C["ok"]), total, len(alive), elapsed))
    if not show_all and len(alive) != total:
        say(paint("（只显示存活主机，加 --all 看全部）", C["dim"]))
    return 0

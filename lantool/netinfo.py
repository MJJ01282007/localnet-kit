# -*- coding: utf-8 -*-
"""本机网络信息：网卡、IPv4/IPv6、掩码、MAC、默认路由。

采集顺序：
    1. psutil（如果装了，最准最快）
    2. Windows: ipconfig /all 解析（纯标准库 fallback）
    3. POSIX:   ip -o addr / ifconfig -a
    4. 兜底:    socket.gethostbyname_ex(hostname)

每条记录字段：
    name      网卡名
    kind      IPv4 / IPv6
    address   地址
    netmask   子网掩码（IPv4）
    prefix    前缀长度
    mac       MAC 地址
    network   网段 CIDR（IPv4 且有掩码时）
    gateway   该网卡上的默认网关
    default   是否承载默认路由
"""

import ipaddress
import os
import re
import socket
import subprocess

from . import C, emit_json, paint, print_table, say, warn

_IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
_MAC_RE = re.compile(r"\b([0-9A-Fa-f]{2}(?:[-:][0-9A-Fa-f]{2}){5})\b")

_GW_WORDS = ("gateway", "网关", "閘道", "ゲートウェイ")
_MASK_WORDS = ("mask", "掩码", "遮罩", "マスク")
_MAC_WORDS = ("physical", "物理", "实体", "實體")


# ---------------------------------------------------------------- 工具

def _decode(data):
    """把命令输出字节解成文本。

    Windows 上 ipconfig/route 的输出是 OEM 代码页（中文系统是 GBK），
    而 Python 3.15 默认 UTF-8 模式会把 text=True 的自动解码搞乱，
    所以这里自己按顺序试编码。
    """
    if not data:
        return ""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    candidates = ["gbk"]
    try:
        import locale
        candidates.append(locale.getencoding())
    except Exception:
        pass
    candidates.extend(["cp1252", "latin-1"])
    for enc in candidates:
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", "replace")


def _run(cmd, timeout=10):
    """跑外部命令拿 stdout，失败返回空串。"""
    try:
        kwargs = {}
        if os.name == "nt":
            kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout, **kwargs)
        return _decode(proc.stdout) or ""
    except Exception:
        return ""


def _mask_to_prefix(mask):
    """255.255.255.0 -> 24；非法返回 None。"""
    try:
        return ipaddress.IPv4Network("0.0.0.0/" + str(mask)).prefixlen
    except Exception:
        return None


def _rec(name, kind, address, netmask=None, mac=None, gateway=None, default=False):
    prefix = _mask_to_prefix(netmask) if (netmask and kind == "IPv4") else None
    network = None
    if kind == "IPv4" and prefix is not None:
        try:
            network = str(ipaddress.ip_interface("%s/%d" % (address, prefix)).network)
        except Exception:
            network = None
    return {
        "name": name,
        "kind": kind,
        "address": address,
        "netmask": netmask,
        "prefix": prefix,
        "network": network,
        "mac": (mac or "").upper().replace(":", "-") or None,
        "gateway": gateway,
        "default": bool(default),
    }


def _is_displayable(addr):
    """过滤掉链路本地/多播这种没意义的地址。"""
    try:
        ip = ipaddress.ip_address(addr)
    except Exception:
        return False
    if ip.is_multicast or ip.is_link_local:
        return False
    return True


# ---------------------------------------------------------------- 路由表

def _default_routes():
    """返回 (网关列表, 主默认路由的网卡地址集合, 主默认路由的网卡名集合)。

    有多条 0.0.0.0/0（比如 Radmin VPN + 物理网卡）时只认 metric 最小的那条，
    否则表格里会同时冒出好几个"默认"。
    """
    gateways, iface_ips, devices = [], set(), set()

    if os.name == "nt":
        text = _run(["route", "print", "-4"])
        best = None  # (metric, gateway, iface_ip)
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 5 and parts[0] == "0.0.0.0" and parts[1] == "0.0.0.0":
                gw, iface = parts[2], parts[3]
                if not _IPV4_RE.match(gw):
                    continue
                gateways.append(gw)
                try:
                    metric = int(parts[-2])
                except (ValueError, IndexError):
                    metric = 9999
                if best is None or metric < best[0]:
                    best = (metric, gw, iface)
        if best is not None:
            gateways = [best[1]]
            iface_ips.add(best[2])
    else:
        text = _run(["ip", "route", "show", "default"])
        for line in text.splitlines():
            m = re.search(r"\bvia\s+(\d+\.\d+\.\d+\.\d+)", line)
            if m:
                gateways.append(m.group(1))
                break
        m = re.search(r"\bdev\s+(\S+)", text)
        if m:
            devices.add(m.group(1))
        if not gateways:
            text = _run(["netstat", "-rn"])
            for line in text.splitlines():
                parts = line.split()
                if len(parts) >= 4 and parts[0] == "default":
                    gateways.append(parts[1])
                    break

    return gateways, iface_ips, devices


# ---------------------------------------------------------------- psutil

def _from_psutil():
    try:
        import psutil  # 可选增强
    except Exception:
        return None

    try:
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
    except Exception:
        return None

    gateways, iface_ips, devices = _default_routes()
    records = []

    for name, alist in addrs.items():
        st = stats.get(name)
        if st is not None and not st.isup:
            continue
        mac = None
        ipv4s, ipv6s = [], []
        for item in alist:
            fam = item.family
            if fam == socket.AF_INET:
                ipv4s.append(item)
            elif fam == socket.AF_INET6:
                ipv6s.append(item)
            elif getattr(psutil, "AF_LINK", None) == fam or hex(fam) == "0x11":
                mac = item.address
        is_default = name in devices or any(a.address in iface_ips for a in ipv4s)

        gw = gateways[0] if (is_default and gateways) else None
        for a in ipv4s:
            if not _is_displayable(a.address):
                continue
            records.append(_rec(name, "IPv4", a.address, a.netmask, mac, gw, is_default))
        for a in ipv6s:
            addr = (a.address or "").split("%")[0]
            if not _is_displayable(addr):
                continue
            records.append(_rec(name, "IPv6", addr, None, mac, gw, is_default))

    # 拿不到路由表时，退化成"第一个有网关的网卡就是默认"
    if records and not any(r["default"] for r in records) and gateways:
        for rec in records:
            if rec["kind"] == "IPv4" and not rec["address"].startswith("127."):
                rec["default"] = True
                rec["gateway"] = gateways[0]
                break

    return records or None


# ---------------------------------------------------------------- ipconfig

def _from_ipconfig():
    text = _run(["ipconfig", "/all"])
    if not text:
        return None

    blocks = []
    cur = None

    for raw in text.splitlines():
        if not raw.strip():
            continue
        stripped = raw.strip()

        # 网卡段标题：顶格、以冒号结尾，比如 "以太网适配器 以太网:"
        if not raw[:1].isspace() and stripped.endswith(":") and ":" not in stripped[:-1]:
            title = stripped[:-1].strip()
            # "以太网适配器 Wi-Fi" -> "Wi-Fi"；"Ethernet adapter Ethernet" -> "Ethernet"
            for sep in ("适配器", "adapter"):
                if sep in title:
                    title = title.split(sep, 1)[-1].strip()
                    break
            cur = {
                "name": title or stripped[:-1].strip(),
                "ipv4": None, "mask": None, "gw": None, "mac": None,
                "ipv6": [], "down": False,
            }
            blocks.append(cur)
            continue

        if cur is None or ":" not in raw:
            continue

        label, value = raw.split(":", 1)
        label_l = label.lower()
        value = value.strip()
        if not value:
            continue

        # 断开的网卡
        if "media state" in label_l or "媒体状态" in label_l or "媒體狀態" in label_l:
            low = value.lower()
            if "disconnected" in low or "断开" in value or "中斷" in value:
                cur["down"] = True
            continue

        m = _MAC_RE.search(value)
        if m and any(w in label_l for w in _MAC_WORDS):
            cur["mac"] = m.group(1)
            continue

        if "ipv6" in label_l or ("%" in value and ":" in value):
            for token in re.split(r"[\s,]+", value):
                token = token.split("%")[0].strip("()（）[],")
                if not token:
                    continue
                try:
                    ipaddress.IPv6Address(token)
                except Exception:
                    continue
                if _is_displayable(token):
                    cur["ipv6"].append(token)
            continue

        ips = _IPV4_RE.findall(value)
        if not ips:
            continue

        if any(w in label_l for w in _GW_WORDS):
            cur["gw"] = ips[0]
        elif any(w in label_l for w in _MASK_WORDS):
            cur["mask"] = ips[0]
        elif cur["ipv4"] is None:
            cur["ipv4"] = ips[0]
        elif cur["mask"] is None:
            # 标签被本地化成看不懂的语言时按 ipconfig 固定顺序兜底：
            # IPv4 地址 -> 子网掩码 -> 默认网关
            cur["mask"] = ips[0]

    gateways, iface_ips, devices = _default_routes()
    records = []

    for blk in blocks:
        if blk["down"]:
            continue
        is_default = blk["ipv4"] in iface_ips
        gw = blk["gw"] or (gateways[0] if (is_default and gateways) else None)
        if blk["ipv4"] and _is_displayable(blk["ipv4"]):
            records.append(_rec(blk["name"], "IPv4", blk["ipv4"], blk["mask"],
                                blk["mac"], gw, is_default))
        for addr in blk["ipv6"]:
            records.append(_rec(blk["name"], "IPv6", addr, None,
                                blk["mac"], gw, is_default))

    if records and not any(r["default"] for r in records):
        for rec in records:
            if rec["kind"] == "IPv4" and rec["gateway"] and not rec["address"].startswith("127."):
                rec["default"] = True
                break

    return records or None


# ---------------------------------------------------------------- ip / ifconfig

def _from_ip_cmd():
    text = _run(["ip", "-o", "addr", "show"])
    if not text:
        return None

    macs = {}
    link = _run(["ip", "-o", "link", "show"])
    for line in link.splitlines():
        m = re.match(r"^\d+:\s+([^:@]+).*?link/ether\s+([0-9a-f:]{17})", line)
        if m:
            macs[m.group(1)] = m.group(2)

    records = []
    gateways, iface_ips, devices = _default_routes()

    for line in text.splitlines():
        m = re.match(r"^\d+:\s+([^:@]+)\s+(inet6?)\s+([0-9a-fA-F:.]+)/(\d+)", line)
        if not m:
            continue
        name, fam, addr, plen = m.group(1), m.group(2), m.group(3), int(m.group(4))
        if not _is_displayable(addr):
            continue
        if fam == "inet":
            mask = str(ipaddress.IPv4Network("0.0.0.0/%d" % plen).netmask)
            is_default = name in devices or addr in iface_ips
            gw = gateways[0] if (is_default and gateways) else None
            records.append(_rec(name, "IPv4", addr, mask, macs.get(name), gw, is_default))
        else:
            is_default = name in devices
            gw = gateways[0] if (is_default and gateways) else None
            records.append(_rec(name, "IPv6", addr, None, macs.get(name), gw, is_default))

    return records or None


def _from_ifconfig():
    text = _run(["ifconfig", "-a"])
    if not text:
        return None

    records = []
    cur_name, cur_mac = None, None
    ipv4, mask = None, None

    def flush():
        if cur_name and ipv4 and _is_displayable(ipv4):
            records.append(_rec(cur_name, "IPv4", ipv4, mask, cur_mac))

    for raw in text.splitlines():
        if raw and not raw[0].isspace():
            flush()
            cur_name = raw.split(":")[0]
            cur_mac, ipv4, mask = None, None, None
            m = re.search(r"ether\s+([0-9a-f:]{17})", raw)
            if m:
                cur_mac = m.group(1)
            continue
        m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)", raw)
        if m:
            ipv4 = m.group(1)
        m = re.search(r"netmask\s+(0x[0-9a-fA-F]+|\d+\.\d+\.\d+\.\d+)", raw)
        if m:
            val = m.group(1)
            if val.startswith("0x"):
                mask = str(ipaddress.IPv4Address(int(val, 16)))
            else:
                mask = val
    flush()

    return records or None


# ---------------------------------------------------------------- 汇总

def _fallback_hostname_ips():
    """最后的兜底：主机名反查出来的 IPv4。"""
    try:
        return [ip for ip in socket.gethostbyname_ex(socket.gethostname())[2]
                if _is_displayable(ip)]
    except Exception:
        return []


def collect():
    """采集本机网络信息，返回 dict。"""
    records, method = None, None

    methods = []
    if os.name == "nt":
        order = [(_from_psutil, "psutil"), (_from_ipconfig, "ipconfig")]
    else:
        order = [(_from_psutil, "psutil"), (_from_ip_cmd, "ip"), (_from_ifconfig, "ifconfig")]

    for getter, label in order:
        try:
            got = getter()
        except Exception:
            got = None
        if got:
            records, method = got, label
            methods.append(label)
            break

    if not records:
        # 兜底：只有地址，没有掩码/MAC
        fallback = _fallback_hostname_ips()
        records = [_rec("(hostname)", "IPv4", ip) for ip in fallback]
        method = "hostname"
        methods.append("hostname")

    gateways, _iface_ips, _devices = _default_routes()

    # 去重（同一网卡同一地址可能出现两次）
    seen, uniq = set(), []
    for rec in records:
        key = (rec["name"], rec["address"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(rec)

    uniq.sort(key=lambda r: (not r["default"], r["kind"] != "IPv4", r["name"], r["address"]))

    return {
        "hostname": socket.gethostname(),
        "platform": os.name,
        "python": ".".join(str(x) for x in __import__("sys").version_info[:3]),
        "method": method,
        "methods": methods,
        "default_gateway": gateways[0] if gateways else None,
        "interfaces": uniq,
    }


def render(data):
    """把 collect() 的结果打印成对齐表格。"""
    host = data.get("hostname") or "?"
    say(paint("本机网络信息", C["title"]) + "  " + paint("主机 %s" % host, C["dim"]))
    say(paint("采集方式: %s    默认网关: %s"
              % (data.get("method") or "-", data.get("default_gateway") or "-"), C["dim"]))
    say()

    rows = []
    for rec in data.get("interfaces", []):
        kind = rec["kind"]
        if kind == "IPv4":
            mask = rec["netmask"] or "-"
            if rec.get("prefix") is not None:
                mask = "%s /%d" % (mask, rec["prefix"])
        else:
            mask = "/%s" % rec.get("prefix") if rec.get("prefix") else "-"

        rows.append([
            rec["name"],
            paint(kind, C["accent"] if kind == "IPv4" else C["dim"]),
            paint(rec["address"], C["hi"] if rec["default"] else None),
            mask,
            rec.get("mac") or "-",
            paint("*" if rec["default"] else "", C["ok"]),
        ])

    if not rows:
        warn("没有发现任何网卡地址（可能全都没连接）。")
        return

    print_table(
        ["网卡", "类型", "地址", "掩码/前缀", "MAC", "默认"],
        rows,
        aligns=["l", "l", "l", "l", "l", "c"],
    )

    nets = sorted({r["network"] for r in data.get("interfaces", [])
                   if r.get("network") and r["kind"] == "IPv4"})
    if nets:
        say()
        say(paint("本机所在网段: ", C["dim"]) + "  ".join(nets))


def run(as_json=False):
    data = collect()
    if as_json:
        emit_json(data)
        return 0
    render(data)
    return 0

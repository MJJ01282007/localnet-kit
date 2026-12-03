# -*- coding: utf-8 -*-
"""把某个目录通过 HTTP 分享到局域网。

    python -m localnet share ./photos --port 8000

启动后打印所有可用地址（http://<局域网IP>:8000/）；
环境里装了 qrcode 就顺手打一个终端二维码，没装就静默跳过。
"""

import http.server
import os
import socket
import sys
import time

from . import C, emit_json, paint, say, warn

DEFAULT_PORT = 8000


def _human_size(num):
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return "%.0f%s" % (num, unit) if unit == "B" else "%.1f%s" % (num, unit)
        num /= 1024.0


def directory_size(root, limit=20000):
    """估算目录大小；文件太多就放弃，避免卡启动。"""
    total, count = 0, 0
    for base, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                continue
            count += 1
            if count >= limit:
                return total, count, True
    return total, count, False


def make_handler(root, quiet=False, log_stream=None):
    stream = log_stream or sys.stderr

    class Handler(http.server.SimpleHTTPRequestHandler):
        server_version = "localnet-kit/1.0"
        sys_version = ""

        def __init__(self, *args, **kwargs):
            super(Handler, self).__init__(*args, directory=root, **kwargs)

        def log_message(self, fmt, *args):
            if quiet:
                return
            try:
                stream.write("  %s  %-15s  %s\n"
                             % (time.strftime("%H:%M:%S"),
                                self.address_string(), fmt % args))
                stream.flush()
            except Exception:
                pass

        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            http.server.SimpleHTTPRequestHandler.end_headers(self)

    return Handler


def _rank(addr):
    """排序权重：常见家庭/办公网段优先，VPN 虚拟网卡排后面。"""
    if addr.startswith("192.168."):
        return 0
    if addr.startswith("10."):
        return 1
    if addr.startswith("172."):
        try:
            if 16 <= int(addr.split(".")[1]) <= 31:
                return 1
        except (ValueError, IndexError):
            pass
    return 3


def _local_ipv4():
    """本机所有可用的私有 IPv4（去重、排除回环）。"""
    from . import netinfo

    urls, seen = [], set()
    try:
        data = netinfo.collect()
    except Exception:
        data = {"interfaces": []}

    for rec in data.get("interfaces", []):
        addr = rec.get("address")
        if rec.get("kind") != "IPv4" or not addr:
            continue
        if addr.startswith("127.") or addr.startswith("169.254."):
            continue
        if addr in seen:
            continue
        seen.add(addr)
        urls.append(addr)

    urls.sort(key=_rank)

    if not urls:
        # 兜底：主机名反查
        try:
            for addr in socket.gethostbyname_ex(socket.gethostname())[2]:
                if addr.startswith("127.") or addr in seen:
                    continue
                seen.add(addr)
                urls.append(addr)
        except Exception:
            pass

    return urls


def print_qr(url):
    """有 qrcode 就打印终端二维码；没有/失败就静默跳过。"""
    try:
        import qrcode
    except Exception:
        return False

    try:
        qr = qrcode.QRCode(border=1)
        qr.add_data(url)
        qr.make(fit=True)
        qr.print_ascii(invert=True)
        return True
    except Exception:
        return False


def share(root, port=DEFAULT_PORT, bind="", as_json=False, quiet=False,
          show_qr=True, open_browser=False):
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        warn("目录不存在: %s" % root)
        return 2

    ipv4 = _local_ipv4()
    urls = ["http://%s:%d/" % (ip, port) for ip in ipv4]
    urls.append("http://127.0.0.1:%d/" % port)

    handler = make_handler(root, quiet=quiet)

    try:
        httpd = http.server.ThreadingHTTPServer((bind, port), handler)
    except OSError as exc:
        warn("端口 %d 起不来: %s" % (port, exc))
        warn("换个端口试试，例如 --port 8080；或者先看谁占着：netstat -ano | findstr :%d" % port)
        return 3

    httpd.daemon_threads = True

    size, count, truncated = directory_size(root)

    if as_json:
        emit_json({
            "task": "share",
            "root": root,
            "bind": bind or "0.0.0.0",
            "port": port,
            "urls": urls,
            "files": count,
            "bytes": size,
            "pid": os.getpid(),
        })
    else:
        say(paint("HTTP 目录分享已启动", C["title"]))
        say(paint("目录: %s" % root, C["dim"]))
        say(paint("大小: %s / %d 个文件%s"
                  % (_human_size(size), count, "+" if truncated else ""), C["dim"]))
        say()
        say(paint("手机/其它电脑在同一局域网下访问：", C["head"]))
        for url in urls[:-1]:
            say("  " + paint(url, C["hi"]))
        say(paint("  本机自测: ", C["dim"]) + urls[-1])
        say()
        say(paint("扫码提示: 手机浏览器扫屏幕上的二维码，或直接手输上面地址。", C["dim"]))
        say(paint("按 Ctrl+C 停止。", C["dim"]))
        say()

        if show_qr and len(urls) > 1:
            if not print_qr(urls[0]):
                say(paint("(未安装 qrcode，跳过终端二维码；pip install qrcode 可开启)", C["dim"]))
            say()

    sys.stdout.flush()
    sys.stderr.flush()
    try:
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            httpd.shutdown()
        except Exception:
            pass
        try:
            httpd.server_close()
        except Exception:
            pass

    if not as_json:
        say()
        say(paint("已停止分享。", C["dim"]))
    return 0

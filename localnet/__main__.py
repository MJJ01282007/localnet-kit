# -*- coding: utf-8 -*-
"""命令行入口：python -m localnet <info|discover|scan|share> ...

    python -m localnet info
    python -m localnet discover
    python -m localnet scan 192.168.1.10 --ports 1-1000,3306,8080
    python -m localnet share ./photos --port 8000
"""

import argparse
import sys

from . import __version__, die, disable_color


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="输出 JSON（给脚本用）")
    common.add_argument("--no-color", action="store_true", default=argparse.SUPPRESS,
                        help="关闭 ANSI 颜色")

    parser = argparse.ArgumentParser(
        prog="localnet",
        description="局域网小工具：本机网络信息 / 存活主机发现 / 端口扫描 / HTTP 目录分享",
        epilog="示例: python -m localnet scan 127.0.0.1 --ports 8000,8765,135",
    )
    parser.add_argument("-V", "--version", action="version",
                        version="localnet-kit %s" % __version__)
    parser.add_argument("--json", action="store_true", help="输出 JSON（给脚本用）")
    parser.add_argument("--no-color", action="store_true", help="关闭 ANSI 颜色")

    sub = parser.add_subparsers(dest="cmd", metavar="{info,discover,scan,share}")

    p_info = sub.add_parser("info", parents=[common],
                            help="查看本机网卡 / IP / 掩码 / MAC / 默认路由")
    p_info.set_defaults(func=_cmd_info)

    p_disc = sub.add_parser("discover", parents=[common],
                            help="发现局域网存活主机（TCP 探活）")
    p_disc.add_argument("target", nargs="?", default=None,
                        help="网段 / 单 IP / 区间，留空则用本机所有私有网段")
    p_disc.add_argument("--ports", default=None,
                        help="判活端口，默认 80,443,22,445,3389,8000,8080,5000")
    p_disc.add_argument("-w", "--workers", type=int, default=100, help="并发数，默认 100")
    p_disc.add_argument("-t", "--timeout", type=float, default=0.5, help="单次超时秒，默认 0.5")
    p_disc.add_argument("--all", action="store_true", help="连无响应主机一起显示")
    p_disc.add_argument("--force", action="store_true",
                        help="目标数超过 %d 时仍然继续" % 4096)
    p_disc.set_defaults(func=_cmd_discover)

    p_scan = sub.add_parser("scan", parents=[common], help="端口扫描")
    p_scan.add_argument("targets", nargs="+", help="IP / 网段，可写多个")
    p_scan.add_argument("--ports", default="1-1000",
                        help="端口表达式，默认 1-1000；例: 1-1000,3306,8080")
    p_scan.add_argument("-w", "--workers", type=int, default=100, help="并发数，默认 100")
    p_scan.add_argument("-t", "--timeout", type=float, default=0.5, help="单次超时秒，默认 0.5")
    p_scan.add_argument("--banner", action="store_true", help="对开放端口抓前 256 字节 banner")
    p_scan.add_argument("--force", action="store_true",
                        help="目标数超过 %d 时仍然继续" % 4096)
    p_scan.set_defaults(func=_cmd_scan)

    p_share = sub.add_parser("share", parents=[common],
                             help="把目录通过 HTTP 分享到局域网")
    p_share.add_argument("directory", nargs="?", default=".", help="要分享的目录，默认当前目录")
    p_share.add_argument("--port", type=int, default=8000, help="监听端口，默认 8000")
    p_share.add_argument("--bind", default="", help="绑定地址，默认 0.0.0.0（全部网卡）")
    p_share.add_argument("--quiet", action="store_true", help="不打印每次访问日志")
    p_share.add_argument("--no-qr", action="store_true", help="不尝试打印终端二维码")
    p_share.set_defaults(func=_cmd_share)

    return parser


# ---------------------------------------------------------------- 子命令

def _cmd_info(args):
    from . import netinfo
    return netinfo.run(as_json=getattr(args, "json", False))


def _cmd_discover(args):
    from . import discover

    if args.target:
        try:
            targets = discover.parse_targets(args.target)
        except Exception as exc:
            die("目标解析失败: %s" % exc)
        hint = args.target
    else:
        nets = discover.local_networks()
        if not nets:
            die("没找到本机私有网段，请显式给一个，例如: localnet discover 192.168.1.0/24")
        targets = discover.targets_from_networks(nets)
        hint = " ".join(str(n) for n in nets)
        if not getattr(args, "json", False):
            print("自动目标: %s" % hint)

    if len(targets) > discover.MAX_HOSTS and not args.force:
        die("目标有 %d 个，超过 %d，确认要扫就加 --force"
            % (len(targets), discover.MAX_HOSTS))

    ports = discover.DEFAULT_PORTS
    if args.ports:
        try:
            from .portscan import parse_ports
            ports = parse_ports(args.ports)
        except Exception as exc:
            die("端口解析失败: %s" % exc)

    return discover.run(
        targets, ports=ports, workers=args.workers, timeout=args.timeout,
        show_all=args.all, as_json=getattr(args, "json", False),
    )


def _cmd_scan(args):
    from . import discover, portscan

    targets = []
    for spec in args.targets:
        try:
            targets.extend(discover.parse_targets(spec))
        except Exception as exc:
            die("目标解析失败(%s): %s" % (spec, exc))

    if len(targets) > discover.MAX_HOSTS and not args.force:
        die("目标有 %d 个，超过 %d，确认要扫就加 --force"
            % (len(targets), discover.MAX_HOSTS))

    try:
        ports = portscan.parse_ports(args.ports)
    except Exception as exc:
        die("端口解析失败: %s" % exc)

    return portscan.run(
        targets, ports=ports, workers=args.workers, timeout=args.timeout,
        want_banner=args.banner, as_json=getattr(args, "json", False),
    )


def _cmd_share(args):
    from . import share
    return share.share(
        args.directory, port=args.port, bind=args.bind,
        as_json=getattr(args, "json", False), quiet=args.quiet,
        show_qr=not args.no_qr,
    )


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if getattr(args, "no_color", False):
        disable_color()

    if not getattr(args, "cmd", None):
        parser.print_help()
        return 0

    try:
        return args.func(args) or 0
    except KeyboardInterrupt:
        print()
        return 130
    except BrokenPipeError:
        return 0


if __name__ == "__main__":
    sys.exit(main())

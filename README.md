# localnet-kit · 局域网工具箱

一个纯标准库的局域网小工具箱：**看本机网络 → 找局域网里的活机器 → 扫端口 → 把目录用 HTTP 丢给手机**。

适合这些场景：家里新装路由器想知道网段；手机连上 WiFi 却找不到电脑的共享目录；临时给同事传一批文件又不想装任何软件；排查「这台设备到底在不在网上」。

纯标准库实现，没有第三方运行时依赖，`git clone` 下来直接跑；Windows / macOS / Linux 通用。

```
+----------------+--------------------------------------------------+
| 子命令         | 干什么                                           |
+----------------+--------------------------------------------------+
| info           | 本机所有网卡的 IPv4/IPv6、掩码、MAC、默认路由    |
| discover       | 按 /24 展开网段，多线程 TCP 探活                 |
| scan           | 端口扫描，开放/关闭/过滤分组，可选 banner        |
| share          | 把目录用 HTTP 分享到局域网，打印可访问地址+二维码|
+----------------+--------------------------------------------------+
```

## 环境要求

- Python **3.9+**（Windows 上直接 `python -m localnet ...`）
- 只依赖标准库
- 可选增强，装了就用、没装不影响：
  - `psutil` —— 网卡信息更准（掩码、状态、MAC 一次拿全）
  - `qrcode` —— `share` 时在终端打一个真二维码

```bash
pip install psutil qrcode   # 可选
```

## 快速开始

```bash
cd localnet-kit

python -m localnet info
python -m localnet discover
python -m localnet scan 192.168.1.10 --ports 1-1000,3306,8080
python -m localnet share ./photos --port 8000
```

---

## 1. info —— 本机网络信息

```bash
python -m localnet info
python -m localnet info --json
```

实际输出（这台机器装了 psutil）：

```
本机网络信息  主机 DESKTOP-D63626U
采集方式: psutil    默认网关: 26.0.0.1

+-----------------------------+------+---------------+-------------------+-------------------+------+
| 网卡                        | 类型 | 地址          | 掩码/前缀         | MAC               | 默认 |
+-----------------------------+------+---------------+-------------------+-------------------+------+
| Radmin VPN                  | IPv4 | 26.141.16.61  | 255.0.0.0 /8      | 02-50-09-13-FB-7A |  *   |
| Loopback Pseudo-Interface 1 | IPv4 | 127.0.0.1     | 255.0.0.0 /8      | -                 |      |
| 以太网                      | IPv4 | 192.168.31.57 | 255.255.255.0 /24 | B0-25-AA-8B-5D-2F |      |
| Loopback Pseudo-Interface 1 | IPv6 | ::1           | -                 | -                 |      |
+-----------------------------+------+---------------+-------------------+-------------------+------+

本机所在网段: 127.0.0.0/8  192.168.31.0/24  26.0.0.0/8
```

采集顺序（前一个拿不到才降级）：

1. `psutil.net_if_addrs()` / `net_if_stats()`
2. Windows：解析 `ipconfig /all`（中文、英文标签都认，认不出就按 ipconfig 固定字段顺序兜底）
3. Linux：`ip -o addr` + `ip -o link`
4. macOS/BSD：`ifconfig -a`
5. 最后兜底：`socket.gethostbyname_ex(socket.gethostname())`（只有地址，没掩码没 MAC）

默认路由按 `route print -4`（Windows）/ `ip route show default` 判定，多条 `0.0.0.0/0` 时只认 metric 最小的那条，所以 VPN 虚拟网卡和物理网卡不会同时挂星。

`--json` 输出结构：

```json
{
  "hostname": "DESKTOP-D63626U",
  "platform": "nt",
  "python": "3.15.0",
  "method": "psutil",
  "methods": ["psutil"],
  "default_gateway": "26.0.0.1",
  "interfaces": [
    {
      "name": "以太网",
      "kind": "IPv4",
      "address": "192.168.31.57",
      "netmask": "255.255.255.0",
      "prefix": 24,
      "network": "192.168.31.0/24",
      "mac": "B0-25-AA-8B-5D-2F",
      "gateway": "192.168.31.1",
      "default": true
    }
  ]
}
```

---

## 2. discover —— 局域网存活主机

```bash
python -m localnet discover                              # 自动用本机所有私有网段
python -m localnet discover 192.168.1.0/24
python -m localnet discover 192.168.1.10-60
python -m localnet discover 10.0.0.5 --all
```

参数：

| 参数 | 默认 | 说明 |
|------|------|------|
| `target` | 空 | 网段 / 单 IP / 区间 / 逗号分隔多个；留空自动取本机私有网段并收敛到 /24 |
| `--ports` | `80,443,22,445,3389,8000,8080,5000` | 判活端口，命中任意一个就算活 |
| `-w/--workers` | `100` | 线程池并发 |
| `-t/--timeout` | `0.5` | 单次 connect 超时（秒） |
| `--all` | 关 | 连无响应主机也列出来 |
| `--force` | 关 | 目标超过 4096 个时才需要 |

实际输出（只扫回环，安全）：

```
局域网存活探测
目标 3 个 × 判活端口 3 个，并发 100，单次超时 0.30s，最坏约 0.9s
端口: 135,8000,8765

  进度 3/3
+-----------+------+----------+--------+
| 地址      | 状态 | 开放端口 |   耗时 |
+-----------+------+----------+--------+
| 127.0.0.1 | 在线 |      135 |  1.1ms |
| 127.0.0.2 | 在线 |      135 | 0.69ms |
| 127.0.0.3 | 在线 |      135 | 0.49ms |
+-----------+------+----------+--------+

完成 共 3 个目标，存活 3 个，用时 0.0s
```

判定方式说明：**只用 TCP connect**（`connect_ex() == 0` 即活）。ICMP 在 Windows 上要管理员权限，而且大量设备默认不回 ping，TCP 反而更接近"这台机器上真跑着服务"。

目标是 `/24` 时就 254 个地址，`/16` 会直接被上限挡住（保护手滑）。

---

## 3. scan —— 端口扫描

```bash
python -m localnet scan 127.0.0.1 --ports 8000,8765,135
python -m localnet scan 192.168.1.10 --ports 1-1000,3306,8080
python -m localnet scan 192.168.1.10 192.168.1.11 --ports 1-65535 -w 300
python -m localnet scan 127.0.0.1 --ports 8000,8080 --banner
```

端口表达式：`80`、`1-1000`、`80,443,3306`、`1-1000,3306,8080`，可以和目标一样逗号叠加。

| 参数 | 默认 | 说明 |
|------|------|------|
| `targets` | 必填 | 一个或多个 IP / 网段 |
| `--ports` | `1-1000` | 端口表达式 |
| `-w/--workers` | `100` | 线程池并发 |
| `-t/--timeout` | `0.5` | 单次超时（秒） |
| `--banner` | 关 | 开放端口抓前 256 字节，取第一行，最长 100 字符 |
| `--force` | 关 | 目标数 > 4096 时放行 |

状态分类：

| 状态 | 判据 |
|------|------|
| `open` | `connect_ex() == 0` |
| `closed` | 连接被拒绝（Windows 10061 / Linux 111） |
| `filtered` | 超时、主机不可达（10065/113/101） |

实际输出：

```
端口扫描
目标 1 个 × 端口 3 个，并发 100，超时 0.50s，最坏约 0.5s
端口: 135,8000,8765

目标 127.0.0.1  (0.00s, 端口 3 个)
+------+------+--------+--------+
| 端口 | 状态 |   耗时 | Banner |
+------+------+--------+--------+
|  135 | open |  1.0ms | -      |
| 8000 | open | 0.66ms | -      |
| 8765 | open | 0.55ms | -      |
+------+------+--------+--------+

完成 1 个目标共发现 3 个开放端口。
```

`--banner` 对 80/443/8000/8080/8888 会先发一个 `HEAD / HTTP/1.0` 再读，其它端口先等对方主动开口。

---

## 4. share —— 把目录 HTTP 分享到局域网

```bash
python -m localnet share ./photos --port 8000
python -m localnet share . --port 8080 --bind 192.168.1.57
```

| 参数 | 默认 | 说明 |
|------|------|------|
| `directory` | `.` | 要分享的目录 |
| `--port` | `8000` | 监听端口 |
| `--bind` | 空（=0.0.0.0） | 只绑某块网卡时填它的地址 |
| `--quiet` | 关 | 不打印每次访问日志 |
| `--no-qr` | 关 | 不尝试终端二维码 |

内部用 `http.server.ThreadingHTTPServer` + `SimpleHTTPRequestHandler`，目录列表自带，大文件流式发送，多线程并发。

实际输出：

```
HTTP 目录分享已启动
目录: C:\Users\MENG\Documents\gh-ready\localnet-kit
大小: 129.5KB / 15 个文件

手机/其它电脑在同一局域网下访问：
  http://192.168.31.57:8778/
  http://26.141.16.61:8778/
  本机自测: http://127.0.0.1:8778/

扫码提示: 手机浏览器扫屏幕上的二维码，或直接手输上面地址。
按 Ctrl+C 停止。

█▀▀▀▀▀▀▀███▀▀█▀▀▀██▀▀▀▀▀▀▀█
█ █▀▀▀█ █ █▀  █▄▄ █ █▀▀▀█ █
█ █   █ █▄▄▄▄▀ ▄▀ █ █   █ █
█ ▀▀▀▀▀ █▀▄ █ █▀█ █ ▀▀▀▀▀ █
█▀█████▀█   ███▀ ▄▀▀██▀▀▀██
...
```

地址排序：`192.168.*` → `10.*` → `172.16-31.*` → 其它（Radmin/ZeroTier 这类虚拟网卡排后面）。二维码只对第一个地址生成；没装 `qrcode` 就静默跳过，只留一行提示。

访问日志走 stderr，格式：`时间  客户端IP  "GET /x HTTP/1.1" 200 -`。

---

## 5. --json

每个子命令都支持 `--json`，写在子命令后面或全局位置都行：

```bash
python -m localnet info --json
python -m localnet --json scan 127.0.0.1 --ports 8000
python -m localnet discover 192.168.1.0/24 --json
```

JSON 里字段全是英文 key，值里的中文不转义（`ensure_ascii=False`）。`share` 的 JSON 打印完启动信息后继续前台运行服务。

## 6. 颜色

- 输出是终端（`sys.stdout.isatty()`）才上色
- Windows 上先跑一次 `os.system("")` 打开 VT100
- 设置环境变量 `NO_COLOR=1` 或加 `--no-color` 强制纯文本
- 红色管道/重定向时自动降级为纯文本

## 7. 限制说明（重要）

- **只实现了 TCP**。ICMP ping 和 ARP 扫描没做：前者在 Windows 要管理员权限，后者要 raw socket 或 `arp -a` 解析，跨平台不稳。
- **IPv6 只显示不扫描**。扫描逻辑全是 IPv4。
- 探活是"端口开着就算活"，一台只开防火墙没开服务的主机会被判定为不在线（这正是设计目标：找能连的服务）。
- `closed` 与 `filtered` 的区分依赖系统返回的错误码，中间有 NAT/防火墙时可能全部落到 `filtered`。
- 大端口段（如 `1-65535`）× 多目标的耗时 = `端口数 / 并发 × 超时`，Windows 上高并发长连接还可能碰到临时端口耗尽；建议 `-w 200` 以内、分段扫。
- 自动网段只取私有地址（10/8、172.16/12、192.168/16），并且强制收敛到 /24，避免一条命令扫出去 6 万多个地址。
- `share` 没有任何鉴权，同网段谁都能看、能下。只在自己信得过的网络里开，用完 Ctrl+C。
- 二维码是终端 ASCII 块，需要等宽字体 + 支持半块字符的终端；手机扫码 App 扫屏幕即可，扫不出来就手输地址。

## 8. 目录结构

```
localnet-kit/
  localnet/
    __init__.py      # 颜色 / 中文对齐表格 / JSON 输出
    __main__.py      # argparse：info / discover / scan / share
    netinfo.py       # 网卡、地址、掩码、MAC、默认路由
    discover.py      # 网段解析、TCP 探活、进度
    portscan.py      # 端口表达式、扫描、分类、banner
    share.py         # ThreadingHTTPServer 目录分享 + 二维码
  localnet.py     # `python -m localnet` 兼容入口
  README.md
  LICENSE            # MIT
  .gitignore
```

## 9. 和 watch 的关系

能力来自 `watch` 项目里的这几处，但代码全部重写：

- `panel.py:68 lan_ips()` / `selfcheck.py:52 lan_ips()` —— 用 `gethostbyname_ex` 拿局域网 IP，拿不到再 `ipconfig` 正则兜底
- `app.py:1298-1309` 启动时打印 `http://<ip>:<port>` 供手机访问
- `app.py:437 _is_lan()` —— 私有网段判断（含 Radmin VPN 的 `26.` 段）

新项目在此基础上补齐了掩码/MAC/默认路由、网段展开、并发扫描、端口表达式、banner、二维码和 JSON 输出；watch 那份 42KB 的 app.py 一行都没搬。

## 相关项目

同系列的独立小工具，每个都能单独用：

| 项目 | 干什么 |
| --- | --- |
| [habit-log](https://github.com/MJJ01282007/habit-log) | 自律记录 + 局域网面板（依赖 localnet-kit） |
| [screen-guard](https://github.com/MJJ01282007/screen-guard) | 一键黑屏/息屏 + 热键守护工具集 |

本项目的定位：局域网工具箱：网卡信息、发现、端口扫描、临时文件共享。

## License

MIT © 2026 MJJ01282007

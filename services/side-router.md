# 旁路由 side-router（CT 210）

2026-12-05 创建，给 Quest 2 头显翻墙用。只有把网关和 DNS 指向它的设备才会经过它；主路由器和家里其他设备都不受影响。

## 为什么要单独搭

- 头显在 WiFi 里填 HTTP 代理 `192.168.1.1:1071` 后，网页和商店都能打开，但**系统更新的下载完全没有流量**。头显后台下载更新的组件不走 WiFi 里设的 HTTP 代理（网上的经验帖说更新走 UDP），直连 Meta 的接口（graph.oculus.com）不通。
- 在路由器上给头显单独开 PassWall 访问控制，会让路由器卡死（见 [../hardware/README.md](../hardware/README.md) 路由器一节），所以不在路由器上做。
- 用台式机开热点、靠 Clash TUN 接管也试过：热点一开，台式机就在 wsd 上掉线，用户不想冒险，放弃了。

## 配置

| 项目 | 配置 |
|---|---|
| 位置 | pve2，LXC 非特权容器，`nesting=1`，开机自启 |
| 系统 | Debian 12（模板 `debian-12-standard_12.2-1`），时区没改（UTC） |
| 资源 | 1 核、512M 内存 + 256M swap、4G 硬盘（local-lvm） |
| 网络 | `192.168.1.61/24`，网关、DNS `192.168.1.1` |
| TUN | `/etc/pve/lxc/210.conf` 末尾加了 `lxc.cgroup2.devices.allow: c 10:200 rwm` 和 `lxc.mount.entry: /dev/net/tun dev/net/tun none bind,create=file` |
| 转发 | `/etc/sysctl.d/99-side-router.conf`：`net.ipv4.ip_forward=1` |
| 登录 | 没设 root 密码，从 pve2 用 `pct enter 210` 或 `pct exec 210 -- <命令>` |

## mihomo

- 版本 v1.19.34（`mihomo-linux-amd64-compatible`），装在 `/usr/local/bin/mihomo`。下载文件的 sha256 和 GitHub 发布页一致（`2763f5b4…`）。
- systemd 服务 `mihomo.service`，开机自启，配置目录 `/etc/mihomo`（`config.yaml` 权限 600，里面有节点密钥）。
- GeoIP 数据库 `/etc/mihomo/geoip.metadb`（MetaCubeX meta-rules-dat 的 `geoip-lite.metadb`），关掉了自动更新（`geo-auto-update: false`），因为容器直连 GitHub 不通。
- 节点：路由器 PassWall 里 mojie 订阅的「日本-优化」1/2/3 三个 vmess + ws 节点，放进 `url-test` 组 `PROXY`，每 1 分钟测速，自动选最快的（2026-12-06 从 5 分钟改成 1 分钟）。**节点是手抄的，机场订阅更新后不会自动同步**，节点失效时要从路由器重新取。
- 规则：私有网段直连 → `.cn` 域名直连 → `GEOIP,CN` 直连 → 其余走 `PROXY`。
- TUN：`stack: mixed`、`auto-route`、`dns-hijack: any:53`，TCP 和 UDP 都接管。
- **流量嗅探（sniffer，2026-12-06 加）**：TLS/QUIC 443、8443 和 HTTP 80、8080-8880，`parse-pure-ip: true`、`override-destination: true`。头显连的是被污染的 IP（它的 DNS 没走旁路由，可能走了主路由器的 IPv6 DNS），嗅探出 SNI 里的域名后，改用域名翻墙。**没有这一项，头显的连接全部失败。**
- 管理接口 `external-controller: 127.0.0.1:9090`，只能在容器里访问。查头显的连接：`pct exec 210 -- python3 /root/mh.py`（会列出节点延迟和 192.168.1.62 的连接）。
- DNS：监听 `0.0.0.0:53`，fake-ip（`198.18.0.1/16`），`ipv6: false`（不返回 AAAA，免得设备走 IPv6 绕过旁路由），上游 223.5.5.5、119.29.29.29。
- 另外开了 `mixed-port: 7890`（`allow-lan`），局域网可以当 HTTP/SOCKS 代理用，测试也方便。

改配置后：`pct exec 210 -- systemctl restart mihomo`，看日志 `pct exec 210 -- journalctl -u mihomo -n 50`。

- 不重启改日志级别：`PATCH http://127.0.0.1:9090/configs`，body `{"log-level":"debug"}`；查完改回 `warning`。
- 改配置前的备份：`/etc/mihomo/config.yaml.bak-20261206`（加 sniffer 之前的版本）。
- 容器里没有 curl，`mihomo` 不在 `pct exec` 的 PATH 里，要写全路径 `/usr/local/bin/mihomo`。

## 测试结果（2026-12-05）

- `dig @192.168.1.61 graph.oculus.com` 返回 fake-ip `198.18.0.4`。
- 经 7890 代理：graph.oculus.com、www.meta.com、securecdn.oculus.com 都能连上，出口 `loc=JP`。
- **当网关用**：在 pve2 上临时加了 `198.18.0.0/16` 和 `1.1.1.1/32` 经 `192.168.1.61` 的路由（测完已删），出口 `loc=JP`，graph.oculus.com 0.8 秒连上，下载约 7.8 MB/s（约 63 Mbps）。
- UDP 没有单独测试。

## Quest 2 系统更新（2026-12-06）

- 头显改成静态 IP 以后，一开始所有连接都失败，原因有两个：
  - 自动测速选中的「日本-优化3」（`t.cnmjcn.cyou`）当时连不上；
  - 头显连的都是被污染的 IP（比如 `graph.oculus.com` → `174.132.167.252`，`portal.fb.com` → `185.45.5.35`，有的还是 Twitter 的 IP）。

  加了流量嗅探以后恢复正常。
- 更新包从 `securecdn-itm1-1.oculus.com` 和 `securecdn.oculus.com` 下载，全是 TCP 443，**没有看到 UDP**。头显还会频繁请求 `graph.facebook.com`、`graph.oculus.com`，每分钟上传好几 MB。
- 实测 3 分钟下了约 1.8GB（约 10MB/s），但头显进度条一直不动，重启后又从头下。之后某次突然开始正常显示进度。具体原因不清楚，可能是之前连接失败太多，把下载任务卡住了。
- 更新完成后用 adb 查到（2026-12-06）：Horizon OS 版本 `210`（`ro.vros.build.version`，系统界面 `com.oculus.systemux` 为 `210.0.0.163.904`），底层 Android 14（`UP1A.231005.007.A1`）；序列号 `1WMHH835FS0491`；`/data` 共 53G，可用 29G。
- USB 调试：开发者模式已开；MacBook（`tianxingdeMacBook-Pro.local`，brew 装的 adb）2026-12-06 在头显里点了「始终允许」，`adb devices` 显示 `device`。之前一直是 `unauthorized`，头显里也找不到授权弹窗；系统更新后在 Mac 上重启 adb 服务、重新连接，弹窗才出现，具体原因不清楚。

## 设备怎么用

在设备的 WiFi 设置里改成静态 IP，网关和 DNS 都填 `192.168.1.61`，并去掉 HTTP 代理。

| 设备 | 静态 IP | 网关 / DNS |
|---|---|---|
| Quest 2 头显（MAC `2C:26:17:D2:85:9F`，DHCP 时拿到 `192.168.1.121`） | `192.168.1.62/24` | `192.168.1.61` |

不想用了就在设备上改回 DHCP；也可以停掉旁路由：`pct stop 210`，并关掉开机自启。

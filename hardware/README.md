# 硬件清单

## pve2 — GMKtec NucBox K6

| 项目 | 配置 |
|---|---|
| CPU | AMD Ryzen 7 7840HS（8 核 16 线程），Radeon 780M |
| 内存 | 64G（系统识别 61G） |
| 硬盘 | KINGBANK KP230 Pro 2TB NVMe |
| 网卡 | `enp2s0`（在用，MAC 84:47:09:31:ea:3a）、`eno1`（未接线）、Wi-Fi |
| 备注 | 安装了 amd64-microcode |

## pve3 — 旧 Intel 小主机（无品牌信息）

| 项目 | 配置 |
|---|---|
| CPU | Intel Xeon E-2286M（8 核 16 线程） |
| 内存 | 64G（系统识别 62G），**从坏掉的 GMKtec M5 上拆过来的** |
| 硬盘 | KINGBANK KP230 Pro 2TB NVMe，**从坏掉的 GMKtec M5 上拆过来的** |
| 网卡 | `eno1`（在用，MAC 30:bf:01:22:20:51）、`enp2s0`（…:52，不要同时接进网桥，会成环）、Wi-Fi |
| 显示 | 接 One-KVM（192.168.1.155） |
| 主板 | AMI Aptio BIOS，Board ID `S210H Series`，BIOS 日期 2020-11-19 |
| 核显 | Intel UHD 630，已开启 GVT-g 切分给虚拟机（见 [../pve/cluster.md](../pve/cluster.md)） |

> ⚠️ **热重启后认不到 NVMe 硬盘**：`reboot` 之后 BIOS 显示 "No NVME Device Found"，停在 BIOS 设置界面。
> 2026-11-01 出现了两次，两次都是**长按电源键关机、拔电再开机**后恢复。
> **在修好之前，pve3 要重启时一律"关机 → 断电 → 开机"，不要直接 reboot。** 待查：刷新 BIOS，或调整 BIOS 里的 NVMe / PCIe 相关设置。

**更换记录**
- 2026-11-01 之前：pve3 是一台 GMKtec M5。主板损坏（通电风扇转，不 POST、HDMI 无输出，拔内存/硬盘测试均无效）。
- 2026-11-01：把 M5 的内存和硬盘装进这台旧 Intel 主机，系统原样启动。因为网卡名变了（`enp1s0` → `eno1`），
  修改了 `/etc/network/interfaces` 的 `bridge-ports`，原文件备份为 `/etc/network/interfaces.bak-m5`。
- 待办：装 `intel-microcode`。

## pve4 — GMKtec NucBox M5

| 项目 | 配置 |
|---|---|
| CPU | AMD Ryzen 7 5700U（8 核 16 线程） |
| 内存 | 64G（系统识别 62G） |
| 硬盘 | KINGBANK KP260 1TB NVMe（MAXIO MAP1602 主控，无 DRAM 缓存） |
| 网卡 | `enp1s0`（在用，Intel I225-V，MAC 84:47:09:28:92:26）、`enp2s0`、Wi-Fi |
| 看门狗 | 主板 SP5100 TCO 硬件看门狗，已启用 |
| 备注 | **有周期性整机卡死的历史**，见 [../runbooks/pve4-freeze.md](../runbooks/pve4-freeze.md)。硬盘空闲约 57°C，偏热 |

## 2026-11-01 健康状况快照

| | CPU 空闲温度 | NVMe 温度 | NVMe 磨损 | 坏块 | 异常断电次数 |
|---|---|---|---|---|---|
| pve2 | 55°C | 48°C | 3% | 0 | 22 |
| pve3 | 49°C | 39°C | 3% | 0 | 53 |
| pve4 | 52°C | 57°C | 3% | 0 | 97 |

查看命令（三台都装了 `lm-sensors`、`nvme-cli`）：`sensors`、`nvme smart-log /dev/nvme0`

## NAS — 群晖，192.168.1.40

- NFS 导出 `/volume1/pve`，在 PVE 里叫存储 `nas`，挂载点 `/mnt/pve/nas`，只存备份。
- 容量约 25T，2026-11-01 清理后剩余约 6.7T。
- SSH 开在 22 端口（`tianxing` 账号，有 sudo），管理命令 `/usr/syno/sbin/synouser`、`synoshare`。DSM 7.2.2，会自动更新系统。
- SMB：协议 SMB1~SMB3，NTLMv1 认证关闭。

### 小米摄像头录像

两台摄像头都通过 SMB 把录像写到 `surveillance/xiaomi_camera_videos/<MAC>/`，用专用账号 `xiaomi-cam`（密码见 credentials.md）。

| 摄像头 | IP | 目录（MAC） |
|---|---|---|
| 1 号（主卧） | 192.168.1.137 | `78DF72CD5D8E` |
| 2 号（客厅） | 192.168.1.232 | `78DF72E8862B` |

- 1 号以前录过 2024-12-11 ～ 2025-07-12 的录像（约 15760 个文件、2.1T），之后摄像头里的 NAS 配置丢失，停止上传。
- 2026-11-03：新建账号 `xiaomi-cam`（只能读写 `surveillance`，应用权限只开 SMB，已验证），用户在米家 App 里把两台都重新配好，2 号是第一次接入。
- 重新接入后，1 号按保留时长自动删除超期的旧录像（从新往旧删，每分钟约 2000 个）。用户确认旧录像不要了，任其删除。
- 米家 App 里保留时长最多 12 个月，到期自动删除，NAS 不会无限增长。
- 米家 App 配置位置：摄像头 → 设置 → 存储设置 → NAS 网络存储。
- 如果以后摄像头登录不上 NAS，再考虑打开 NTLMv1（会降低 SMB 安全性）。

### 视频（Jellyfin 用）

- 在 `backup` 共享的 `nas1/` 下（`/volume1/backup/nas1`，约 14T）：`video/` 11T、`3t/` 2.7T、`2t/` 432G、`suning/`、`picture/`。视频约 7500 个、13.6T。
- `backup` 共享占了 NAS 大部分空间（14T），用 ACL 权限模式，NFS 也导出给了 192.168.1.0/24。
- 只读账号 `media-ro` 给 pve2 挂载用，见 [../services/jellyfin.md](../services/jellyfin.md)。

### Cloudflare 隧道（cloudflared 套件）

- 2026-11-16 发现。SynoCommunity 的 Cloudflared 套件，令牌模式（`tunnel run --token`，令牌在 `/var/packages/cloudflared/var/token`），tunnelID `42b310cb-b4d6-4589-a54f-41729f8adfb9`。**规则在 Cloudflare 后台**（Zero Trust → Networks → Tunnels），本地改不了。日志 `/volume1/@appdata/cloudflared/cloudflared.log`。
- 2026-11-16 把程序从 2023.8.2 换成官方 **2026.11.0**（SHA256 `51f7c68b…a51fd`，按官方发布页核对），套件外壳不变。旧程序备份 `/volume1/@appdata/cloudflared/cloudflared-2023.8.2.bak`。重启套件：`sudo /usr/syno/bin/synopkg restart cloudflared`（sudo 的 PATH 里没有 synopkg）。**以后套件中心若升级该套件，程序会被换回旧版**，需重新替换。
- 隧道是从家里主动连出去的，不需要开防火墙端口，端口扫描查不出来。
- 2026-11-16 用临时 API 令牌（只有 DNS 编辑权限，2026-11-23 过期，未入库）删除了 8 条指向本隧道、目标设备已不存在的 DNS 记录：video、lucky、win11、mac、casaos、gitlab、api、jenkins（`tcp`、`jump` 本来就没有 DNS 记录）。删除前的完整 DNS 备份：[../backups/cloudflare-dns-tianxing.site-20261116.json](../backups/cloudflare-dns-tianxing.site-20261116.json)。删除后这些名字落到通配记录 `*` → Vercel，不再进家里。同日令牌加了隧道权限后，隧道 `home` 的 ingress 也删了这 8 条（配置版本 94 → 95，NAS 上 cloudflared 已收到新配置）。删除前配置备份：[../backups/cloudflare-tunnel-home-config-v94-20261116.json](../backups/cloudflare-tunnel-home-config-v94-20261116.json)。同日按用户决定把 openwrt、xiaomi 两条（路由器后台）的隧道规则和 DNS 也删了（版本 95 → 96，备份 [../backups/cloudflare-tunnel-home-config-v95-20261116.json](../backups/cloudflare-tunnel-home-config-v95-20261116.json)），**隧道现在没有任何公网主机名**。套件按用户要求继续运行。
- 隧道开着 `warp-routing`，并有私有网络路由 **`192.168.0.0/16` → home**：登录了该 Zero Trust 组织的 WARP 客户端可以访问整个家里内网。2026-11-16 用户决定**保留**；谁能加入组织还没查（需要 Access 相关权限）。
- 同一帐户下还有别的隧道（`08988457-…`：code-lab、dist、expo-dev、livekit、msg-gw、us-net、wecom-bridge；`f218c1dc-…`：work），不在家里，没动。
- 当天的 12 条公网规则（域名 `tianxing.site`）：

  | 域名 | 指向 | 状态 |
  |---|---|---|
  | openwrt、xiaomi | `http://192.168.1.1`（路由器后台） | **公网能直接打开 LuCI 登录页，没有 Access 保护** |
  | jump | `http://192.168.1.50`（dokploy VM 200） | 在线，返回 404 |
  | video | `http://192.168.2.162:8096` | 设备不存在 |
  | lucky | `http://192.168.1.163:16601` | 设备不存在 |
  | win11 / tcp | `rdp://`、`tcp://192.168.1.135:3389` | 设备不存在 |
  | mac | `tcp://192.168.1.108:7864` | 设备不存在 |
  | casaos | `http://192.168.1.207` | 设备不存在 |
  | gitlab | `https://gitlab.tianxing.site`（192.168.1.33） | 设备不存在 |
  | api | `http://192.168.1.24` | 设备不存在 |
  | jenkins | `http://192.168.1.32:8080` | 设备不存在 |

## 路由器 — iStoreOS，192.168.1.1

- iStoreOS 22.03.7（OpenWrt），x86_64（Intel Celeron N4100 4 核、16G 内存、4×2.5G Intel `igc` 网卡、120G SSD）。SSH 22 端口，`root` 登录（密码见 credentials.md）。
- **网络与外网接入**：
  - 电信 PPPoE 拨号，2026-11-07 实测曾有公网 IPv4（`114.221.84.8`）；**2026-11-23 及 2026-12-02 复查已变为 CGNAT**（`pppoe-wan` 分配 `100.72.90.x`，出口公网 IP `114.221.47.207`；2026-12-05 重启路由器后出口公网 IP 为 `114.221.45.135`），另有公网 IPv6 前缀 `/60`（`240e:3a6:607:1630::/60`）。
  - 2026-12-02 实测家里 CGNAT + 软路由 `fullcone=1` 为 **NAT1（Full Cone 全锥形 NAT）**，公司（`DESKTOP-85IUMOO`，南京电信 NAT4）与家里 UDP 打洞实测 5/5 直通，延迟 3.5~4.9 ms。
  - 带宽约下行 200M、上行 50M。已装但没启用：WireGuard 内核模块、ZeroTier、DDNS 脚本（含 Cloudflare）、DDNSTO。
- 跳板机没有路由器的 SSH 密钥，目前只能用密码登录。
- 实测速度（2026-11-07，跳板机直连）：下载约 240 Mbps（腾讯 CDN，10 线程），上传约 57 Mbps（Cloudflare，4 线程）。
- **2026-12-02 残留清理、冗余服务关闭、DHCP 静态绑定与网络调优**（原配置备份 `/etc/config/{firewall,passwall_server,dhcp,samba4,nlbwmon,system}.bak-20261202`、`/etc/sysctl.conf.bak-20261202`、`/etc/rc.local.bak-20261202`）：
  - 删除已卸载 Lucky 的防火墙 include `firewall.LUCKY_go` 及 `/var/etc/LUCKY.include`；禁用已关闭 UPnP 的 `firewall.miniupnpd` include（消除 `zone_wan_*` 重复的 `MINIUPNPD` 跳转规则）。
  - 删除 `passwall_server` 里残留的无 TLS 7890 VLESS 节点条目（`0f857c2aaed54f01b4ce477a63c2b437`），防止误开总开关重新暴露。
  - 清理 `/etc/config/dhcp` 中冲突/过期记录：删除重复的 `nas.tianxing.site → 192.168.1.118`（仅保留 `192.168.1.40`）、7 条已删旧集群域名（`k8s`/`harbor`/`gitlab`/`api`/`minio`/`homepage`/`rancher`）以及 `security.debian.org → mirrors.ustc.edu.cn` CNAME；公司内网 `address=/zczy.ai/172.20.21.146` 保留；`dnsmasq` 缓存 `cachesize` 从 `1000` 调大到 `4096`。
  - 新增 4 条 DHCP 静态 IP 绑定（`/etc/config/dhcp` `host`，开启 `dns=1`）：`DESKTOP-0GE8DG9`（`58:47:ca:71:93:ca` → `.117`）、`onecloud`（`ca:48:02:22:80:c5` → `.155`）、`xiaomi-cam-1`（`78:df:72:cd:5d:8e` → `.137`）、`xiaomi-cam-2`（`78:df:72:e8:86:2b` → `.232`）；系统日志缓冲 `system.@system[0].log_size` 从 `64` KB 调大到 `512` KB（`/sbin/logd -S 512`）。
  - 停用并禁用路由器上空跑的文件共享服务：`samba4`、`wsdd2`、`nfsd`、`nfs`、`rpcbind`（原 `samba4` 误绑了 `lan wan`，顺手改为仅 `lan`）；保留 `wpad` 和 `modemmanager`/`adb-enablemodem` 以备后续即插即用。
  - 网络缓冲与 WAN 调优：`/etc/sysctl.conf` 调大 `rmem_max`/`wmem_max` 至 `4MB`、`netdev_max_backlog=4096`、`rps_sock_flow_entries=32768`；`nlbwmon` 缓冲区从 `512KB` 调大至 `1MB`（消除 `Out of memory` / `No buffer space available` 报错）；`/etc/rc.local` 持久化 `eth0` Ring Buffer `256 → 2048` 及 `rx-0` 的 RPS 四核分流（`rps_cpus=f`、`rps_flow_cnt=4096`）。
  - 验证通过：8 线程满速下载测试（172 MB / 7.25s ≈ 190 Mbps）中 4 个 CPU 核心均分担了包处理，`eth0` 硬件 FIFO 丢包率从约 0.67% 降至 0.36%，`nlbwmon` 零报错；4 台静态绑定设备的 `.lan` 域名解析、`nas.tianxing.site`、`*.zczy.ai`、直连上网、PassWall 1070/1071 代理、Home Assistant（:8123）、易有云（:8897）、群晖 NAS（:5000）均正常。
- **外网方向放行的端口**（2026-11-09 起只剩易有云 8897，另有系统默认的 DHCP 68）（IPv4 和 IPv6 都放行，wan 区默认 DROP，没有端口转发，UPnP 已关闭）：
  | 端口 | 来源 | 说明 |
  |---|---|---|
  | ~~7890 TCP+UDP~~ | PassWall 服务端（`PSW-SERVER` 链） | **2026-11-08 已关闭**（`passwall_server.global.enable=0`，备份 `/etc/config/passwall_server.bak-20261108`）。原来是 2024-09 建的 VLESS 入站，无 TLS、`accept_lan=1`，等于一个不加密的公网回家入口。和 OpenClash 的 7890（局域网 HTTP 代理，OpenClash 已关）不是一回事。关闭后局域网代理 1070/1071 实测正常 |
  | 8897 TCP | 易有云 linkease（fw3 规则） | 在运行，当天看到有外部连接 |
  | ~~18811 TCP~~ | Lucky（`LUCKY` 链） | **2026-11-09 已关闭，Lucky 已整个卸载**（4 个包：lucky、luci-app-lucky、luci-i18n-lucky-zh-cn、app-meta-lucky；配置目录 `/etc/config/lucky.daji` 留着没删）（关掉 FileBrowser 的 `AutoFirewall`，删除规则）。原来：没有程序监听。2026-11-09 查明：是 Lucky 内置 **FileBrowser（网页文件管理）** 模块的端口，模块已关闭（`Enable=false`），但开着"自动放行防火墙"（`AutoFirewall=true`），规则残留。Lucky 的端口转发、STUN、DDNS 都是空的；管理页不允许外网访问（`AllowInternetaccess=false`）。Lucky 所有功能都没有规则（定时任务、网络唤醒、反向代理、证书等全空），实际没在用；配置备份 `/root/lucky-config-bak-20261108.tgz` |
- 从外网测 TCP 端口时注意：公司的测试环境会替任意 TCP 连接假应答，结果不能用，要在路由器上用 `tcpdump -ni pppoe-wan` 看包是否真的到达。ICMP 不受影响。
- 装了 OpenClash 0.46.110、PassWall 4.78、PassWall2，**主开关都是关的**：家里设备上网全部直连，不做透明代理。
- 7890 端口原来是 PassWall **服务端**（passwall_server，xray 入站），不是给局域网用的代理；2026-11-08 已关闭，见上方端口表。

### 局域网代理（2026-11-03 开启）

- PassWall 只开了"Socks 服务"（`socks_enabled=1`），主开关 `enabled=0` 保持关闭，所以**只提供代理端口，不接管任何设备的流量**。
- **SOCKS5：`192.168.1.1:1070`**，**HTTP：`192.168.1.1:1071`**，节点"日本-优化"（`4G9M7EQ1`，vmess），出口东京（Jellyfin/MetaTube 刮削用）。
- **2026-12-08 新增美区独立代理**：**SOCKS5：`192.168.1.1:1072`**，**HTTP：`192.168.1.1:1073`**，节点"美国LA-优化-GPT"（`vuEei4aQ`），出口洛杉矶，专供 Google Gemini Decisions API 等美区限定接口使用（原配置备份 `/etc/config/passwall.bak-20261208`）。
- 用途：Jellyfin/MetaTube 刮削（FANZA 只认日本 IP）、家里机器下载 GitHub 等被墙的资源。
- 改之前的配置备份在路由器 `/etc/config/passwall.bak-20261104`。
- 节点来自 6 个机场订阅、共 30 个 vmess 节点；节点失效时在 PassWall 网页"Socks 配置"里换节点（备用：日本-优化2、日本-优化3）。
- 已验证：经代理能访问 JavBus、FANZA、MGStage、GitHub；JavDB、AVBASE 对 curl 返回 Cloudflare 403。不走代理时出口仍是南京。

### Tailscale 异地组网（2026-12-02 部署）

- 安装方式：官方静态二进制 **Tailscale `1.104.7`**（`tailscale_1.104.7_amd64.tgz`，SHA256 `e56693ff…cd8d16c` 校验通过），二进制位于 `/usr/sbin/tailscale` 和 `/usr/sbin/tailscaled`，状态文件 `/etc/tailscale/tailscaled.state`。
- 自启服务：`/etc/init.d/tailscale`（OpenWrt procd 守护，已 `enable` 开机自启；强制 `TS_DEBUG_FIREWALL_MODE=iptables`，监听内核 TUN `tailscale0` 及 UDP `41641`）。
- 防火墙（备份 `/etc/config/firewall.bak-tailscale-20261202`）：新增 `tailscale` 区域绑定 `tailscale0`，仅放行 `tailscale ↔ lan` 转发，`wan` 区域未作修改、不暴露额外公网端口。
- 启动参数：`tailscale up --hostname=home-router --advertise-routes=192.168.1.0/24 --accept-dns=false --accept-routes=false`（不接管软路由 DNS、不接收外部路由；默认开启子网 SNAT，家里设备看到的源地址为 `192.168.1.1`）。
- 节点信息：账号 `tian4job@gmail.com`，节点名 `home-router`（`home-router.tailbd02c.ts.net`），Tailscale IPv4 `100.123.240.43`，`netcheck` 正常（UDP/IPv4/IPv6 均通，`MappingVariesByDestIP: false`）。
- 同步清理：群晖 NAS（`192.168.1.40`）上 2023 年遗留的旧版 Tailscale 套件（`1.44.0`，`userspace-networking` 模式，`100.88.155.41`）已于 2026-12-02 停止（`synopkg stop Tailscale`）。
- 卸载/回滚：`/etc/init.d/tailscale stop && /etc/init.d/tailscale disable`，删除 `/etc/init.d/tailscale`、`/usr/sbin/tailscale*`、`/etc/tailscale`，还原 `/etc/config/firewall.bak-tailscale-20261202` 并重载防火墙。

### WireGuard 与 IPv6 DDNS（2026-12-02 部署，供手机小火箭分流）

- 装包：`wireguard-tools`（`1.0.20210424-3`）、`luci-proto-wireguard`（内核模块 `kmod-wireguard` 原已有）。
- 接口与自启：`/etc/wireguard/wg0.conf` + `/etc/init.d/wg0`（`START=91`，已 `enable` 开机自启；不依赖重启 `netifd`），虚拟网卡 `wg0` IP `10.66.66.1/24`、MTU `1280`、监听 UDP `51866`。密钥存 `/etc/wireguard/{server.key,server.pub,phone.key,phone.pub,phone.psk}`（权限 `700`/`600`）。
- 客户端节点：`Phone-Shadowrocket`（`10.66.66.2/32`，含 PresharedKey）；手机小火箭仅分流 `IP-CIDR,192.168.1.0/24,回家-WireGuard,no-resolve`，与翻墙节点共存。
- 防火墙（备份 `/etc/config/firewall.bak-wg-20261202`）：
  - `firewall.allow_wg_v6`：仅放行 `wan` 区域 **IPv6** UDP `51866` 入站（不放行 IPv4）；
  - `firewall.wireguard`：绑定设备 `wg0`，仅放行 `wireguard ↔ lan` 转发；
  - `firewall.wg_lan_snat`：对 `10.66.66.0/24` 进入 `lan` 做 `MASQUERADE`（家里设备看到源 IP 为 `192.168.1.1`，避免被 Windows/NAS 防火墙拦截）。
- IPv6 DDNS（备份 `/etc/config/ddns.bak-20261202`）：
  - 域名：**`wg.tianxing.site`**（Cloudflare AAAA 记录，灰云不代理，TTL `120`）；
  - 服务：`ddns.wg_ipv6`（`cloudflare.com-v4`，`Bearer` API Token，已 `enable` 开机自启），每 5 分钟通过 `/etc/ddns/get_wan_ipv6.sh` 读取 `pppoe-wan` 当前非 deprecated 全局 IPv6，指定 `dns_server=223.5.5.5` 绕开本地 `dnsmasq` 的 `filter_aaaa=1`。日志 `/var/log/ddns/wg_ipv6.log`。
- 卸载/回滚：`/etc/init.d/wg0 stop && /etc/init.d/wg0 disable && /etc/init.d/ddns stop && /etc/init.d/ddns disable`，删除 `/etc/init.d/wg0`、`/etc/wireguard`、`/etc/ddns`，还原 `/etc/config/{firewall.bak-wg-20261202,ddns.bak-20261202}`。

### 坑：PassWall 访问控制一开，路由器就卡死（2026-12-05，已恢复）

想让 Quest 2 头显（`192.168.1.121`，MAC `2C:26:17:D2:85:9F`）单独走代理连 Meta，在 PassWall 里做了两处修改：主开关 `enabled` 保持 0，打开访问控制 `acl_enable=1`，再加一条只匹配头显 MAC 的规则（TCP 走"日本-优化"，UDP 不代理，dns2socks + 1.1.1.1，`filter_proxy_ipv6=1`）。

- **结果**：PassWall 11 秒就启动完成，日志显示规则已加载（`REDIRECT:11201`），家里其他设备上网和 DNS 都正常；但**路由器本机的服务全部卡死**：LuCI、`/ubus`、SSH（握手超时）、1070/1071 代理。一共试了三次，现象一样，卡死前看到负载 5.7。具体原因没查到。
- 前两次用 ubus `uci apply` 带 `rollback`，确认请求也被卡住，3 分钟后自动回滚，回滚后马上恢复。第三次用 LuCI 的 `passwall/set_node` 接口提交并重启（不带回滚），卡了约 15 分钟（16:07～16:22）后路由器自己缓过来，跳板机上的守候脚本马上 SSH 进去撤销了修改；随后用户又断电重启了一次。
- 现在配置和改之前一样（`acl_enable=0`，没有 Quest2 规则）。改之前的完整配置备份在跳板机 `~/backups/router-passwall-uci-20261204.json`（ubus `uci get` 导出的 JSON）。
- **结论：不要在这台路由器上打开 PassWall 的访问控制。** 要给某台设备单独翻墙，就在那台设备上填 `192.168.1.1:1071` 代理；需要全部流量都翻墙的（比如 Quest 系统更新），用旁路由 CT 210，见 [../services/side-router.md](../services/side-router.md)。
- 其他踩到的点：
  - 通过 HTTP `/ubus` 调 `uci commit` 会返回 Access denied，只能用 `uci apply`；
  - 路由器的 `file read` 也没有权限；
  - 跳板机没有 sshpass，用密码 SSH 要靠 `SSH_ASKPASS`。

## 无线 AP — 小米路由器 AX6000（RA72），192.168.1.243

- 型号：小米路由器 AX6000（`xiaomi.router.ra72`，MAC `d4:da:21:53:49:84`，固件 `1.0.122`），摆放在客厅一米多高的机柜顶面。
- 工作模式：有线中继 AP 模式（`netmode=2`），接在软路由 `eth1` 口（协商 2500Mbps 全双工，0 丢包）。管理密码见 [../credentials.md](../credentials.md)。
- Wi-Fi 配置（双频合一关闭，穿墙功率 `max`，Wi-Fi 6 和 Beamforming 开启）：
  - **2.4GHz（`Xiaomi_D261`）**：保持 **自动信道（当前信道 `1`）、自动频宽 `20/40MHz`**。⚠️ **避坑（2026-12-02 实测）**：曾将 2.4GHz 固定为 `信道 11 / 20MHz`，导致拓竹 A1 打印机（ESP32 Wi-Fi，`3c:84:27:fe:0c:94`，`192.168.1.213`）直接搜不到该 SSID；恢复为自动信道 + 自动 `20/40MHz` 后立刻恢复连接（`ping 4~7ms`）。
  - **5GHz（`Xiaomi_D261_5G`）**：2026-12-02 从自动低信道 `48` / 自动 `160MHz`（含 DFS 雷达信道，法规限功率且功率密度低）调整为 **固定高功率非雷达信道 `149`、频宽 `80MHz`**。
  - 实测调整后远端设备及摄像头 5G 信号提升：`xiaomi-cam-1` `60 → 66`、`xiaomi-cam-2` `86 → 90`、远端设备 `.116` `16 → 22`。
- 备注：客厅到最远房间隔墙多，单台 AP 物理上限约 2 格；若远端房间有网口，后续可加一台红米 AX3000T / AX3000 组有线 Mesh。

## One-KVM — 192.168.1.155

- onecloud 刷的 One-KVM（kvmd 3.291），网页登录账号 admin（**默认密码未改**）。
- 目前 HDMI 和 USB 接在 pve3 上，没有接电源控制。
- 视频流设成 MJPEG 才能正常出画面（H.264 模式下显示黑屏）。
- API 要点见 [../runbooks/access.md](../runbooks/access.md)。

## Windows 台式机 — DESKTOP-0GE8DG9，192.168.1.117

- 装了 wsd（workspaced），开启了"执行命令"，是从外面操作家里网络的入口。
- 有 OpenSSH 客户端，临时密钥在 `C:\Users\tianxing\.ssh\pve_claude`。

### 访问公司网络（易有云 + Clash Verge，2026-11-19）

- 易有云客户端在这台电脑上建了 WireGuard 网卡 `easetun`，公司网段 `172.20.x.x` 走它。
- 域名解析：路由器 `/etc/dnsmasq.conf` 第 38 行 `address=/zczy.ai/172.20.21.146`，所有 `*.zczy.ai` 都解析到这个 IP（之前就有，不是这次加的）。另外 Windows hosts 里有 `172.20.21.107 security-admin.zczy.com`。
- 坑：**Clash Verge Rev（2.5.10）开 TUN 时会接管 DNS**（网卡 `Meta`，DNS `198.18.0.2`，返回 fake-ip），`*.zczy.ai` 解析成 `198.18.x.x`，不走易有云，域名打不开；用 IP 访问正常。关掉 TUN 后正常（2026-11-19 实测解析到 `172.20.21.146`，curl 能连上）。
- 已在全局覆写配置 `%APPDATA%\io.github.clash-verge-rev.clash-verge-rev\profiles\Merge.yaml` 加了例外（备份 `Merge.yaml.bak-20261119`）：TUN `route-exclude-address: 172.20.0.0/16`；`zczy.ai`/`zczy.com`/`zczy100.com` 加进 `fake-ip-filter`，并用 `nameserver-policy` 交给路由器 192.168.1.1 解析；`hosts` 里补了 `security-admin.zczy.com`。订阅本身已有 `DOMAIN-SUFFIX,zczy.ai,DIRECT` 规则。
- 覆写要在 Clash Verge 里重新加载订阅（或重启软件）才生效。**开 TUN 后的效果还没实测**。

### 移动热点（2026-12-05 试过，已放弃）

- 想用热点加 Clash TUN 给 Quest 2 翻墙。台式机有线网口在用，无线网卡 Killer Wi-Fi 6E AX1675x 空着（驱动 23.150.0.4，`Hosted network supported: No`，只能用 Windows「移动热点」）。
- 改过的地方：
  - 打开了无线网卡的开关（原来是关的）；
  - 移动热点名改成 `homelab-vr`，密码见 credentials.md，频段设为「自动」。
- 频段固定 5GHz 时启动报 `WiFiDeviceOff`，改成自动后能启动。
- **热点一开，台式机就在 wsd 上掉线**，热点关掉后恢复，试了两次都这样。原因没查（可能和易有云 `easetun` 的路由有关）。移动热点默认开着「节能」，5 分钟没有设备连上会自动关闭。
- 用户不想冒险，放弃这个办法，改用旁路由 CT 210。热点现在是关的。

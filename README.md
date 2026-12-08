# homelab

家里的 PVE 集群和周边设备的配置、操作记录和故障处理手册。

> 账号密码见 [credentials.md](credentials.md)（明文，**仓库必须保持私有**）。

最后更新：2026-12-08

## 网络

- 网段：`192.168.1.0/24`，网关 / DNS：`192.168.1.1`
- 家里的网络**连不上** Docker Hub、GitHub、download.proxmox.com（极慢）。处理办法见
  [runbooks/docker-image-relay.md](runbooks/docker-image-relay.md)，软件源统一用国内镜像。

## IP 分配表

| IP | 设备 | 说明 |
|---|---|---|
| 192.168.1.1 | 路由器 | 网关、DNS，iStoreOS；局域网代理 SOCKS5 :1070 / HTTP :1071（日本节点），见 [hardware/README.md](hardware/README.md) |
| 192.168.1.2 | pve2 | PVE 节点，GMKtec NucBox K6 |
| 192.168.1.3 | pve3 | PVE 节点，旧 Intel 小主机（2026-11-01 从坏掉的 M5 换过来） |
| 192.168.1.4 | pve4 | PVE 节点，GMKtec NucBox M5 |
| 192.168.1.40 | nas | 群晖 NAS，NFS 共享给 PVE 存备份 |
| 192.168.1.50 | dokploy（VM 200） | Docker 部署平台，Dokploy 面板 :3000；托管家庭看护 AI 监控面板 :8089 |
| 192.168.1.51 | pbs（VM 201） | Proxmox Backup Server，网页 :8007 |
| 192.168.1.53 | home-jump（CT 203，pve2） | 跳板机：wsd + ssh，Claude 从外面进家里网络的入口，见 [services/home-jump.md](services/home-jump.md) |
| 192.168.1.54 | jellyfin（CT 204，pve2） | Jellyfin 影音服务器 :8096，见 [services/jellyfin.md](services/jellyfin.md) |
| 192.168.1.55 | wechat-win（VM 205，pve2） | Windows 11 Enterprise LTSC 2024 微信托管机，见 [services/auto-win.md](services/auto-win.md) |
| 192.168.1.56 | qq-win（VM 206，pve2） | Windows 11 Enterprise LTSC 2024 QQ 托管机，见 [services/auto-win.md](services/auto-win.md) |
| 192.168.1.57 | bambu-win（VM 207，pve2） | Windows 11 Enterprise LTSC 2024 拓竹托管机（Bambu Studio v2.9.2.62），见 [services/auto-win.md](services/auto-win.md) |
| 192.168.1.58 | qbittorrent（CT 208，pve2） | qBittorrent 磁力/BT 下载机 :8080（已停机备用，`onboot=0`），见 [services/qbittorrent.md](services/qbittorrent.md) |
| 192.168.1.60 | xunlei-win（VM 209，pve2） | Win11 Enterprise LTSC 2024 迅雷下载机（落盘 NAS `backup/nas1/qb-downloads/xunlei`，网页批量投递 http://192.168.1.53:8088），见 [services/xunlei.md](services/xunlei.md) |
| 192.168.1.61 | side-router（CT 210，pve2） | 旁路由：mihomo TUN，网关和 DNS 指向它的设备走日本节点翻墙，见 [services/side-router.md](services/side-router.md) |
| 192.168.1.62 | Quest 2 头显 | 静态 IP，网关和 DNS 设为 192.168.1.61 |
| 192.168.1.117 | DESKTOP-0GE8DG9 | 家里的 Windows 台式机，装了 wsd，是远程操作家里网络的**备用**入口（主入口是 home-jump） |
| 192.168.1.155 | One-KVM | 网络 KVM（onecloud 刷机），目前接在 pve3 上 |
| 192.168.1.243 | 小米 AX6000（RA72） | 无线 AP（有线中继模式），接在软路由 `eth1`（2.5G），见 [hardware/README.md](hardware/README.md) |

## 目录

| 路径 | 内容 |
|---|---|
| [hardware/](hardware/) | 每台物理设备的型号、配置、更换记录 |
| [pve/cluster.md](pve/cluster.md) | 集群、存储、备份策略、监控和防死机配置 |
| [pve/vms.md](pve/vms.md) | 虚拟机清单 |
| [pve/upgrade-8-to-9.md](pve/upgrade-8-to-9.md) | 2026-11-01 PVE 8 → 9 升级记录和踩过的坑 |
| [services/dokploy.md](services/dokploy.md) | Docker 部署平台 |
| [services/pbs.md](services/pbs.md) | PBS 备份服务器、备份策略 |
| [services/auto-win.md](services/auto-win.md) | Windows 自动化操作机 |
| [services/jellyfin.md](services/jellyfin.md) | Jellyfin 影音服务器 |
| [services/qbittorrent.md](services/qbittorrent.md) | qBittorrent 磁力 / BT 下载机 |
| [services/xunlei.md](services/xunlei.md) | 迅雷下载机（VM 209）与网页批量投递面板 |
| [services/side-router.md](services/side-router.md) | 旁路由（给 Quest 2 等设备翻墙） |
| [services/cam-monitor.md](services/cam-monitor.md) | 家庭看护 AI 实时监控平台（Dokploy + go2rtc + Gemini Decision 1 + 时间线/日报） |
| [apps/cam-monitor/](apps/cam-monitor/) | 家庭看护 AI 监控应用源码与 Docker Compose（由家里 Dokploy Git 拉取部署） |
| [runbooks/](runbooks/) | 远程访问方式、故障处理手册 |
| [scripts/](scripts/) | 可复用的脚本 |

## 待办

- [ ] 修改密码：PVE root（三台相同）、One-KVM（仍是出厂默认密码）、dokploy VM 的 ubuntu 用户、PBS 的 root 和 debian 用户
- [x] 部署 PBS，VM 200 每日增量备份（2026-11-01）
- [x] `daily-pbs` 每日增量备份清单：VM 200（dokploy）、CT 203（home-jump）、CT 204（jellyfin）、VM 205（wechat-win）、VM 206（qq-win）、VM 207（bambu-win）、VM 209（xunlei-win）；CT 208（qbittorrent）已停机备用并移出每日备份；旧机 VM 202（auto-win）于 2026-12-03 彻底删除
- [x] 清理旧虚拟机第一批（2026-11-02）：k8s 一组及配套、旧 jump、idea、llm-server、旧 Dokploy、mcp-server，共 15 台及其备份
- [ ] 继续清理：剩下 7 台旧 Windows（100、101、115、116、119、120、124）和几台 Linux 桌面，等用户决定
- [x] Jellyfin 重建为 CT 204（pve2，2026-11-03），旧 VM 109 已删；后续 MetaTube 刮削和清理见 services/jellyfin.md
- [ ] pve3 安装 `intel-microcode`
- [ ] pve3 热重启后认不到 NVMe 硬盘，待查（见 hardware/README.md），修好前重启要"关机 → 断电 → 开机"
- [ ] pve4 若再死机：查 pve3 上的 `/var/log/netconsole-remote.log`，考虑跑 memtest
- [ ] pve4 硬盘空闲 57°C 左右，考虑加散热片
- [x] Cloudflare 隧道清理（2026-11-16）：NAS 上 cloudflared 升级到 2026.11.0，隧道 `home` 的 10 条公网主机名和 DNS 全部删除，见 hardware/README.md
- [x] 路由器配置优化（2026-12-02）：清理防火墙/PassWall 服务端/DNS 残留、停用空跑 Samba/NFS、4 台关键设备加 DHCP 静态绑定、调大 DNS 与日志缓冲、优化内核网络缓冲与 `eth0` Ring Buffer/RPS，见 [hardware/README.md](hardware/README.md)
- [ ] 改路由器 root 密码（纯数字，且和 Dokploy 面板相同；路由器后台曾经通过隧道暴露在公网），顺手给 `home-jump` 配 SSH 公钥并限制 Dropbear 仅监听 `lan`
- [ ] Cloudflare Zero Trust：确认谁能加入组织（WARP 私有网络路由 `192.168.0.0/16` → home 按用户要求保留）
- [x] 异地组网（2026-12-02）：实测电信 CGNAT 为 NAT1（公司 NAT4 ↔ 家里直通延迟 3~4 ms），已在软路由部署 Tailscale `1.104.7`（`home-router`，`100.123.240.43`，子网路由 `192.168.1.0/24`）并停用 NAS 旧版 Tailscale `1.44.0`；另已部署原生 WireGuard（IPv6 UDP `51866`）+ Cloudflare IPv6 DDNS（`wg.tianxing.site`）供手机小火箭分流直连，见 [hardware/README.md](hardware/README.md) 路由器一节
- [ ] 不再需要时删除临时 SSH 密钥 `claude-pve-upgrade`（见 [runbooks/access.md](runbooks/access.md)）

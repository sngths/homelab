# qBittorrent 磁力 / BT 下载机（CT 208）

2026-12-03 新建。目前因冷门磁力资源由 [VM 209 迅雷下载机](xunlei.md) 接管，**CT 208 已停机备用**（`onboot=0`，已移出 `daily-pbs`，软路由 `firewall.allow_qb_v6` 已设为 `enabled=0`；需要作无版权屏蔽备胎时随时 `pct start 208` 即可启用）。

## 基本信息

| 项目 | 值 |
|---|---|
| 位置 | pve2，CT 208 `qbittorrent`，无特权 LXC（`nesting=1`），开机自启 |
| 系统 | Debian 12（中科大镜像源），2 核 / 2G 内存（+512M swap）/ 8G 硬盘（`local-lvm`） |
| 内网地址 | `192.168.1.58/24`（网关/DNS `192.168.1.1`） |
| 公网 IPv6 | SLAAC 自动获取（固定 EUI-64 后缀 `::be24:11ff:fe23:1fcc`） |
| WebUI | http://192.168.1.58:8080 （中文界面，账号 `admin`，密码见 [../credentials.md](../credentials.md)） |
| 软件版本 | `qbittorrent-nox` `v4.5.2`（systemd 服务 `qbittorrent-nox.service`，开机自启） |
| BT 监听端口 | `51413`（TCP + UDP，同时监听 IPv4 与公网 IPv6，已关闭 UPnP） |
| 备份 | 已加入 `daily-pbs`（每天 03:00，仅备份容器系统与种子配置，不含 NAS 挂载目录） |

## 下载目录隔离挂载（NAS）

- **落盘位置**：群晖 `/volume1/backup/nas1/qb-downloads`（在 Jellyfin `backup` 共享下，方便按需加入媒体库）。
- **权限隔离**：
  - 在群晖新建专用 SMB 账号 `qb-rw`（密码见 [../credentials.md](../credentials.md)，凭据存于 pve2 `/root/.nas-qb-rw.cred`）。
  - ACL 仅给 `/volume1/backup` 遍历只读、给 `/volume1/backup/nas1/qb-downloads` 完整读写（`rwxpdDaARWc--:fd--`），`media-ro` 自动继承只读权限。
  - pve2 宿主机 `/etc/fstab`（原备份 `/etc/fstab.bak-qb-20261203`）仅挂载该子目录到 `/mnt/nas-qb`：
    ```
    //192.168.1.40/backup/nas1/qb-downloads /mnt/nas-qb cifs rw,vers=3.0,credentials=/root/.nas-qb-rw.cred,uid=100000,gid=100000,file_mode=0664,dir_mode=0775,iocharset=utf8,_netdev,nofail,x-systemd.automount,x-systemd.mount-timeout=30 0 0
    ```
  - 容器 `mp0: /mnt/nas-qb,mp=/downloads`：CT 208 内只能读写这一个独立目录，完全碰不到 `nas1/` 原有的 14T 历史数据。

## 速度优化配置

1. **软路由 IPv6 入站精准放行**（2026-12-03，原配置备份 `/etc/config/firewall.bak-qb-20261203`）：
   - 规则 `firewall.allow_qb_v6`：放行 `wan → lan`、目标后缀 `::be24:11ff:fe23:1fcc/::ffff:ffff:ffff:ffff`、协议 `tcp` + `udp`、端口 `51413`。
   - 后缀匹配方式在电信重新拨号更换 `/60` 前缀后依然自动生效；`8080` WebUI 绝不暴露公网。
2. **每日自动同步精选公开 Tracker 列表**：
   - 脚本：容器内 `/usr/local/bin/update-qb-trackers.py`（cron `/etc/cron.d/qb-trackers` 每天 04:15 执行）。
   - 通过路由器局域网代理 `http://192.168.1.1:1071`（直连自动兜底）聚合 `trackerslist.com`、`ngosang/trackerslist`、`XIU2/TrackersListCollection` 精选列表（首次拉取去重后 **143 个**可用 Tracker），调用本机 qBittorrent API 热写入 `add_trackers`。
3. **并发与缓存参数**（适配批量多任务挂机）：
   - 同时下载上限 `15`、活动任务上限 `30`、全局最大连接数 `500`、单任务最大连接 `100`、磁盘缓存 `256 MB`、未完成文件追加 `.!qB` 后缀，开启 DHT / PeX / LSD。

## 日常使用（批量粘贴 & 浏览器一键推送）

- **批量粘贴多条磁力**：直接打开 `http://192.168.1.58:8080`（公司走 Tailscale、手机走小火箭 WireGuard 均可直达），点击左上角 **`+`（添加磁力链接）**，把几十行 `magnet:?xt=...` 整段粘贴进去即可全部自动追加 Tracker 并开始下载。
- **电脑浏览器右键一键推送**（推荐 Chrome / Edge 安装免费扩展 **Torrent Control**）：
  - 类型选 `qBittorrent`，地址填 `http://192.168.1.58:8080`，填入 `admin` 和密码；
  - 以后在网页看到磁力链接直接 **右键 → Add to qBittorrent**，3 秒内家里 NAS 自动开下。

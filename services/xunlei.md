# 迅雷下载机（VM 209）与网页批量投递面板

2026-12-03 新建。采用 **「轻量 Win11 Enterprise LTSC 2024 跑官方 PC 免费迅雷 + home-jump 网页批量一键投递」** 架构，实现 0 会员费、不限任务数、25+ MB/s 跑满宽带，且完全告别手动开远程桌面复制粘贴。

## 基本信息

| 项目 | 配置 |
|---|---|
| VMID / 名称 | **209 / `xunlei-win`**，位于 pve2，开机自启，已加入 `daily-pbs` |
| 系统 | Windows 11 Enterprise LTSC 2024（Build `26100.9974`，从模板 VM 900 完整克隆，已锁死 Windows Update 与 Event-24 防黑屏） |
| 资源 | 4 核 / 4G 内存（`balloon=0`）/ 100G 磁盘（`local-lvm`） |
| 网络 / 主机名 | `192.168.1.60/24` / `DESKTOP-XUNLEI01` |
| 账号 | `auto`（管理员，开机自动登录，密码见 [../credentials.md](../credentials.md)） |
| 软件 | 官方 PC 版迅雷（`XunLeiWebSetup25.1.50.1752dl.exe`，深圳迅雷数字签名校验通过），已关闭自动更新、加入 Defender 排除项 |
| 下载落盘位置 | `Z:\xunlei` → 群晖 NAS `/volume1/backup/nas1/qb-downloads/xunlei`（使用隔离账号 `qb-rw`，完全碰不到原有 14T 历史数据） |

## 开机自启与 NAS 映射

- `AutoMount-NAS-Z`（计划任务，`AtLogOn` Interactive）：执行 `C:\ProgramData\map-nas-z.ps1`，写入 `cmdkey` 并持久映射 `Z:` → `\\192.168.1.40\backup\nas1\qb-downloads`。
- `AutoStart-Xunlei`（计划任务，`AtLogOn + 12s` Interactive）：执行 `C:\ProgramData\start-xunlei-max.ps1`，确保 `Z:` 盘就绪后拉起 `ThunderStart.exe`，启动完成后自动最小化隐藏回空白桌面（防止重启后 PVE 控制台直接露出任务列表）。
- `xl-show` / `xl-hide`（按需计划任务）：执行 `C:\ProgramData\xl-win.ps1`，按需唤出满屏迅雷或一键最小化所有窗口恢复空白桌面。
- `xl-clip`（按需计划任务）：将 `C:\ProgramData\xl-clip.txt` 写入交互桌面剪贴板供迅雷读取。

## 网页批量投递面板（`xunlei-web`，隐私模式）

- **访问地址**：**http://192.168.1.53:8088** （网页表单登录 + 30 天 HttpOnly Cookie 免重复输入，同时兼容 HTTP Basic Auth；账号 `tianxing`，密码见 [../credentials.md](../credentials.md)，环境变量存于 home-jump `/etc/xunlei-web.env` `chmod 600`；不暴露公网）
- **运行位置**：`home-jump`（CT 203），源码 [`scripts/xunlei-web.py`](../scripts/xunlei-web.py)，systemd 服务 `xunlei-web.service`（`jump` 用户，开机自启）。
- **隐私与核心能力**：
  1. **平时自动隐藏**：VM 209 迅雷默认最小化在后台下载，PVE 网页点开 209 控制台只看到纯空白桌面；网页打开后默认折叠画面和文件列表（绝不自动拉取截图和文件名）。
  2. **批量粘贴一键投递**：投递时后台自动唤出迅雷最大化 → 粘贴解析 → 自动点击「立即下载」→ 3 秒后自动再次最小化藏回空白桌面。
  3. **按需展开丝滑实时桌面（noVNC）+ 自动隐藏**：点「展开迅雷实时桌面」时后台自动唤出迅雷并经内置 RFC 6455 WebSocket 代理直连 `pve2` 的 `qm vncproxy 209`（一次性 30 秒过期 16 位票据，兼容老款 iPad Safari 的单文件 `rfb-bundle.js` + 纯 ES5 前端 + 兼容模式兜底），支持 **30~60fps 实时画面、左键/右键/双击/鼠标滚轮/拖拽滚动条/全键盘打字/全屏操作**，另提供手机/iPad 端「↑/↓ 滚动」与「中文粘贴」辅助条；点「隐藏迅雷并收起」、关闭标签页 5 秒后、或实时桌面无键鼠操作超过 3 分钟后，后台守护线程会自动断开 VNC 并将迅雷最小化回空白桌面。
  4. **防偷跑公网上传双保险（2026-12-04）**：
     - **底层网桥硬限速**：在 `pve2` 部署持久化 systemd 服务 `vm209-upload-limit.service`（`/etc/nftables-vm209.nft`，`table bridge vm209_ratelimit`），按 VM 209 MAC `bc:24:11:5a:92:39` 过滤：完全放行局域网流量（写群晖 NAS `192.168.1.40` 千兆无损）、TCP 小包控制/ACK（`<=128B`，保证满速下载零损失）及 DNS；其余发往公网的上传（UDP PCDN、做种大包）硬限速 **150 KB/s**（实测从 `8.9 MB/s` 压降至 `122 KB/s`）。
     - **闲置自动停止（真正 0 上传）**：`xunlei-web` 后台每分钟检测 NAS 目录 `/mnt/nas-qb/xunlei` 最新写入时间，若连续 **15 分钟**无任何写入且无实时桌面连接，自动优雅停止迅雷及 `DownloadSDKServer` 进程；网页右上角另提供手动 **「停止迅雷(0上传)」** 按钮，下次投递或展开实时桌面时后台自动重新拉起迅雷。

## 实测结果（2026-12-03）

- 同一批 4 个国内冷门/断种大视频磁力对比：
  - qBittorrent（CT 208，满血 IPv6）：0 KB/s ～ 572 KB/s；
  - VM 209 免费 PC 迅雷（经 `http://192.168.1.53:8088` 批量投递）：单任务跑出 **25.3 MB/s**（跑满家里 240M 宽带），直接落盘群晖 `backup/nas1/qb-downloads/xunlei`。

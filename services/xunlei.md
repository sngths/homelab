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
- `AutoStart-Xunlei`（计划任务，`AtLogOn + 12s` Interactive）：执行 `C:\ProgramData\start-xunlei-max.ps1`，确保 `Z:` 盘就绪后拉起 `ThunderStart.exe` 并自动最大化为 1280×800 满屏（零常驻脚本）。
- `xl-clip`（按需计划任务）：将 `C:\ProgramData\xl-clip.txt` 写入交互桌面剪贴板供迅雷读取。

## 网页批量投递面板（`xunlei-web`）

- **访问地址**：**http://192.168.1.53:8088** （公司走 Tailscale、手机走小火箭 WireGuard、家里直连均可打开；不暴露公网）
- **运行位置**：`home-jump`（CT 203），源码 [`scripts/xunlei-web.py`](../scripts/xunlei-web.py)，systemd 服务 `xunlei-web.service`（`jump` 用户，开机自启）。
- **核心能力**：
  1. **批量粘贴一键投递**：一次粘贴 1 条或几十条 `magnet:?` / `thunder://` / `ed2k://` / `http(s)://` 链接，自动清洗杂文字 → 写入 VM 209 剪贴板 → 自动呼出/识别迅雷新建任务 → 轮询像素检测磁力解析完毕并自动点击「立即下载」（迅雷默认智能勾选视频、过滤广告 `.url` 文件）。
  2. **实时监控 + 网页直接点屏**：内置每 8 秒自动刷新的迅雷实时画面，点击图片任意位置即可远程发送 QMP 点击（遇到偶发广告/提示框直接在网页点 `×` 或按 `Esc`，无需开 RDP）。
  3. **NAS 文件清单**：实时展示群晖 `/volume1/backup/nas1/qb-downloads/xunlei` 里的下载进度文件与大小；顶部提供一键跳转 qBittorrent 备胎（`http://192.168.1.58:8080`）和 Jellyfin（`http://192.168.1.54:8096`）。

## 实测结果（2026-12-03）

- 同一批 4 个国内冷门/断种大视频磁力对比：
  - qBittorrent（CT 208，满血 IPv6）：0 KB/s ～ 572 KB/s；
  - VM 209 免费 PC 迅雷（经 `http://192.168.1.53:8088` 批量投递）：单任务跑出 **25.3 MB/s**（跑满家里 240M 宽带），直接落盘群晖 `backup/nas1/qb-downloads/xunlei`。

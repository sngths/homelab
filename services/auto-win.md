# Windows 自动化操作机（VM 202）

2026-11-01 创建。专门用来自动化操作**没有接口、只能点界面的软件**（微信、Bambu Studio 等）。

## 设计原则

- **虚拟机里只装普通软件，不装自动化程序。** 截屏和鼠标键盘控制都从虚拟机**外面**（PVE / QEMU）做：
  - 截屏：`qm monitor` 的 `screendump`（脚本见下）
  - 键盘：`qm sendkey <vmid> <键>`，或 QMP 的 `input-send-event`
  - 鼠标：QMP `input-send-event`（tablet 绝对坐标）
- 这样 Windows 看到的是"真实的 USB 键盘鼠标"在操作，没有 SendInput 产生的"程序注入"标记；虚拟机里也找不到自动化进程。
- 不往微信等软件里注入代码、不读内存。
- 行为要像人：鼠标有轨迹、操作间隔随机、控制频率。

## 虚拟机

| 项目 | 内容 |
|---|---|
| VMID / 名称 | 202 / auto-win，原在 pve3 上，**2026-12-03 已彻底删除（`qm destroy 202 --purge`）**（PBS 历史备份暂留，业务已完全由 pve2 VM 207 `bambu-win` 接管） |
| 系统 | Windows 11 专业版 **25H2**（build 26200.9711）简体中文，用 24H2 官方镜像安装后于 2026-11-02 通过 Windows 更新升级，**未激活**（用户自己处理） |
| 配置 | 8 核 / 16G（关闭 balloon）/ 150G |
| CPU | `host,hidden=1`（隐藏 KVM 特征） |
| 硬盘 / 网卡 | SATA / Intel e1000e：用 Windows 自带驱动，不出现 "Red Hat VirtIO" 设备 |
| 固件 | OVMF（UEFI）+ 安全启动 + TPM 2.0 |
| IP | 192.168.1.52（固定，DNS 192.168.1.1、223.5.5.5） |
| 账号 | `auto`（管理员），开机自动登录，密码见 [../credentials.md](../credentials.md) |
| 计算机名 | DESKTOP-AUTO01 |
| 远程桌面 | 已开启（3389） |
| 电源 | 不休眠、不关屏、无锁屏 |

## 无人值守安装

安装文件在 pve3 的 `/root/unattend-202/`（`autounattend.xml` + `setup.ps1`），打包成
`local:iso/unattend-202.iso` 挂在 ide0 上。Windows 安装程序会自动读取光驱根目录的 `autounattend.xml`：

- 自动分区、选专业版（通用安装密钥，不激活）、建本地账号、跳过联网和微软账号
- 首次登录执行 `setup.ps1`：固定 IP、关闭休眠和锁屏、开远程桌面和 ping

开机时要在 "Press any key to boot from CD" 那几秒按键，用 `qm sendkey 202 ret` 连按即可。全程约 13 分钟。

## 从外面截屏

```bash
# 在 pve3 上（需要 python3-pil）
echo 'screendump /tmp/202.ppm' | qm monitor 202
python3 -c "from PIL import Image; Image.open('/tmp/202.ppm').save('/tmp/202.jpg', quality=80)"
```

注意：screendump 截的是虚拟机的标准显示输出（`vga: std`）。以后加了 GVT-g 虚拟显卡，要确认截屏还能拿到正确的画面。

## 已安装 / 已配置（2026-11-01）

| 项目 | 说明 |
|---|---|
| GVT-g 虚拟显卡 | `hostpci0: 0000:00:02.0,mdev=i915-GVTg_V5_4`，Windows 显示为 Intel UHD Graphics 630，驱动 31.0.101.2140（Windows 更新自动装的） |
| OpenSSH 服务端 | Win32-OpenSSH 10.4（MSI），默认 shell 是 PowerShell，公钥在 `C:\ProgramData\ssh\administrators_authorized_keys`。**仅用于管理**，以后可以停掉 |
| Bambu Studio | 02.08.02.61，静默安装（`/S`）。向导：区域中国内地、不加入体验计划、只选 A1、默认耗材、装了网络插件、防火墙已放行 |
| 默认输入法 | 英文键盘（`HKCU\Control Panel\International\User Profile\InputMethodOverride = 0409:00000409`）。中文拼音保留，需要时切换 |

### 显卡的现状

桌面目前由标准虚拟显示（`vga: std`，Windows 里是 Microsoft Basic Display Adapter）输出，Intel 虚拟显卡没有接显示器。
所以 Bambu Studio 自动用了它自带的软件渲染 `C:\Program Files\Bambu Studio\mesa\opengl32.dll`（CPU 渲染），
3D 视图显示正常，8 核下够用。

想让 Intel 显卡真正参与渲染，要让桌面改由 Intel 虚拟显卡输出（GVT-g 的 display / dmabuf，或者去掉 std VGA），
但那样 `screendump` 就截不到画面了，要换截屏方式。目前启动时 QEMU 还提示 `VFIO dma-buf not supported in kernel`。暂不处理。

## 外部控制工具 vminput

[`scripts/vminput.py`](../scripts/vminput.py)，装在 pve3 的 `/usr/local/bin/vminput`。通过 QMP（`/var/run/qemu-server/<vmid>.qmp`）发送
`input-send-event`，Windows 收到的是虚拟 USB 键盘 / 平板的真实输入事件。

```bash
vminput 202 key meta_l                  # 按键 / 组合键（qcode，用 - 连接，如 ctrl-shift-ret）
vminput 202 type "bambu studio"         # 逐字输入（仅 ASCII），字符间隔随机
vminput 202 click 644 532               # 沿随机贝塞尔曲线移动后单击（坐标按 1280x800）
vminput 202 click 36 250 left 2         # 双击
vminput 202 scroll 3                    # 滚轮
```

注意：
- 中文输入法在"中"状态下，输入的字母会变成拼音候选，所以默认输入法设成了英文键盘。
- 在 PowerShell 窗口里单击会进入"选择"模式（标题出现"选择"），按 Esc 退出。
- Bambu Studio 选打印机那一页，要点卡片右上角的勾选框，点图片没用。

## 本机一体化工具 aw（推荐）

**任何电脑都能用（2026-11-02 创建，2026-12-03 切至新托管机）**：`aw` 也装在跳板机 `home-jump:/home/jump/.local/bin/aw`，默认指向 **VM 207 `bambu-win`**，支持 `-t bambu|wechat|qq|legacy` 切换目标，在跳板机上自动本地执行。
使用说明放在跳板机 `~/README-auto-win.md`（仓库备份 `claude-skills/auto-win/README-on-home-jump.md`）：

```bash
wsd exec home-jump -- 'aw shot -' | base64 -d > /tmp/aw.jpg                  # 截图一条命令取回
wsd exec home-jump -- 'aw do "click 115 48" --shot -' | base64 -d > /tmp/aw.jpg
wsd exec home-jump -- 'aw put 机器名:路径/model.stl'                          # 跳板机用 wsd get 拉文件再放进虚拟机
```

wsd exec 会把参数拼成一行交给 shell，所以整条 aw 命令要放在单引号里。改了 `scripts/aw.py` 后要同步到跳板机。

本机已链接到 `~/.local/bin/aw`，任意目录可用。默认经跳板机 home-jump，`AW_VIA=win` 改走 Windows 台式机。其他 Claude 会话通过全局技能 `auto-win`（`~/.claude/skills/auto-win/SKILL.md`，仓库备份在 `claude-skills/auto-win/`）获得用法说明。

[`scripts/aw.py`](../scripts/aw.py)，在本机运行，一次往返完成"动作 → 等待 → 截屏"，截屏约 1 秒。

```bash
python3 scripts/aw.py shot /tmp/aw.jpg                          # 全屏截图（1280x800）
python3 scripts/aw.py shot /tmp/z.jpg --crop 250 90 640 60 1.5  # 裁剪并放大，看小字
python3 scripts/aw.py do "click 115 48" "wait 2" "key ctrl-i" --wait 2 --shot /tmp/aw.jpg
python3 scripts/aw.py do 'type C:\Users\auto\Desktop\in\a.stl' "key ret" --noshot
python3 scripts/aw.py text "收纳盒"        # 中文：经剪贴板 Ctrl+V 粘贴到当前输入框
python3 scripts/aw.py put ./model.stl      # 复制文件到虚拟机 C:\Users\auto\Desktop\in
python3 scripts/aw.py ps "Get-Process"     # 虚拟机里执行管理命令
```

工作方式：我（Claude）截屏 → 看图找到按钮坐标 → 点击，循环进行；不需要另外装 AI 模型。

- `text` 的原理：把文本写到虚拟机临时文件，触发计划任务 `aw-clip`（以 auto 交互身份运行隐藏的 PowerShell 执行 Set-Clipboard），再从外部按 Ctrl+V。
  这是唯一会在虚拟机里短暂启动进程的操作。
- Bambu Studio 首页搜索框是嵌入网页，**第一次点击只是激活，要再点一次**才能输入。
- 2026-11-02 实测：传入 20mm 立方体 → 导入（Ctrl+I，文件名框输入完整路径）→ 切片单盘，全程外部键鼠完成。

## 待办

- [x] 2026-11-02 登录拓竹账号 `sngths`（手机号 13045875254，短信验证码登录），同步了云端预设。
  打印机 A1 设备名 `3DP-039-506`，带 AMS lite（4 槽），在"设备"页可看摄像头、温度、打印进度。
  已选"不再提醒 Beta 版本更新"。
- [x] 通过 Windows 更新升级到 25H2（2026-11-02）。方法：策略 `HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate` 设 `TargetReleaseVersion=1`、`ProductVersion=Windows 11`、`TargetReleaseVersionInfo=25H2`，再以 SYSTEM 计划任务调用 `Microsoft.Update.Session` COM 扫描 → 下载 → 安装（直接通过 SSH 调用会报 E_ACCESSDENIED）
- [x] 系统优化（2026-12-02）：编写通用优化脚本 [`scripts/win-optimize.ps1`](../scripts/win-optimize.ps1) 并在 VM 202 落地——禁止 Windows Update 自动重启、关闭 Edge 后台自启（9 个进程）/OneDrive/小组件/Copilot、停用 `DiagTrack`/`WSearch`/`SysMain`/`Spooler`、关闭 Toast 弹窗与窗口过渡动画、切换高性能电源、配置 RDP 断开事件（Event ID 24）自动切回本地 `console`（经 `aw-rdp-console` 计划任务防黑屏）、将 Bambu Studio 目录加入 Defender 排除项。
- [ ] Windows 激活（用户自己处理）
- [ ] 将多机外部控制封装为统一 MCP（覆盖 `bambu` / `wechat` / `qq` 三台虚拟机 + 拓竹 A1 状态/摄像头）
- [ ] 中文文字输入（微信等需要）：考虑剪贴板粘贴，或外部切换输入法后输入拼音

## LTSC 2024 托管模板与微信 / QQ 虚拟机（2026-12-02，PVE2）

为托管微信、QQ 等桌面软件并避免抢占 `auto-win` 桌面焦点，在更稳定的 **pve2** 上使用微软官方原版 **Windows 11 Enterprise LTSC 2024**（`zh-cn_windows_11_enterprise_ltsc_2024_x64_dvd_cff9cd2d.iso`，SHA256 `2CB21649…03F5AC` 校验通过）建立了标准托管模板，并克隆出两台独立虚拟机。

| VMID / 名称 | 角色 | IP | 主机名 | 配置 | 状态 / 说明 |
|---|---|---|---|---|---|
| **900 / win11-ltsc-tpl** | PVE 基础模板 | 临时 `192.168.1.59` | `WIN11-LTSC-TPL` | 4 核 / 4G / 100G | 无人值守安装（`/root/unattend-ltsc`、`unattend-ltsc.iso`），内置 WebView2 `158.0.4370.45`、OpenSSH（含 `jump@homelab` 公钥）、`win-optimize.ps1` 优化；2026-12-03 已更新至最新累积安全补丁 **Build `26100.9974`**（2026-11）并锁定 Windows Update、WinSxS 清理后 C 盘 `22.9G` |
| **205 / wechat-win** | 微信托管机 | `192.168.1.55` | `DESKTOP-WECHAT01` | 4 核 / 4G / 100G | 完整克隆，开机自启，已加入 `daily-pbs`，已装官方微信 `4.2.1`（并加 Defender 排除），系统 Build `26100.9974`（已锁定更新），C 盘 `23.4G`，RDP 3389 / SSH / 外部 `vminput` 均已验证 |
| **206 / qq-win** | QQ 托管机 | `192.168.1.56` | `DESKTOP-QQ01` | 4 核 / 4G / 100G | 完整克隆，开机自启，已加入 `daily-pbs`，已装官方 **QQ `9.9.37`（NTQQ x64）**（并加 Defender 排除），系统 Build `26100.9974`（已锁定更新），C 盘 `23.1G`，RDP 3389 / SSH / 外部 `vminput` 均已验证 |
| **207 / bambu-win** | 新拓竹托管机 | `192.168.1.57` | `DESKTOP-BAMBU01` | 8 核 / 8G / 100G | 完整克隆，开机自启，已加入 `daily-pbs`，已装最新 **Bambu Studio v02.09.02.62**、完成向导（中国内地 + A1 + 网络插件 100%），系统 Build `26100.9974`（已锁定更新），C 盘 `23.4G`；2026-12-03 已登录 `sngths` 并实测连上 `3DP-039-506` 与 AMS lite，3D 视图、在线模型库与实时状态均正常 |

- **系统补丁与更新锁定（2026-12-03）**：四台 LTSC 2024（VM 205 / 206 / 207 / 模板 900）均已由原版基线 `26100.1742` 经检查点 `KB5129195`（`26100.9457`）升级至 2026-11 最新累积安全更新 **`KB5132061`（Build `26100.9974`）**，含 `.NET`（`KB5127690`）及 Defender 平台/病毒库更新，复查 0 剩余补丁后已通过新版 [`scripts/win-optimize.ps1`](../scripts/win-optimize.ps1) 彻底锁定 Windows Update（`NoAutoUpdate=1`、`ExcludeWUDriversInQualityUpdate=1`、`wuauserv=Disabled`），并清空 `SoftwareDistribution\Download` 缓存。以后每半年/一年如需手动补丁，临时执行 `Set-Service wuauserv -StartupType Manual` 并通过 SYSTEM 计划任务调用 `Microsoft.Update.Session` 安装，完成后重跑 `C:\ProgramData\win-optimize.ps1 -SkipStopProcesses` 即可重新锁定。

- 硬件仿真与 `auto-win` 一致：`host,hidden=1`、SATA + Intel `e1000e`、OVMF + TPM 2.0、`balloon=0`、`vga: std`、`tablet: 1`。
- **pve2** 已安装 `python3-pil`、`wimtools` 和 `/usr/local/bin/vminput`（与 pve3 相同），外部截屏和 QMP 键鼠已实测可用。
- **业务软件开机自启（2026-12-03 配置）**：通过 Windows 计划任务（`AtLogOn` + 10 秒延迟，`Interactive` 会话）自动拉起：
  - VM 207：`AutoStart-BambuStudio` → [`scripts/start-bambu-max.ps1`](../scripts/start-bambu-max.ps1)（装在 `C:\ProgramData\start-bambu-max.ps1`）：启动前将 `BambuStudio.conf` 的 `window_mainframe` 末尾标志置为 `1`，拉起 `bambu-studio.exe` 后等主窗口出现调用一次 `ShowWindow(SW_MAXIMIZE)` 即退出（零常驻进程，确保每次启动稳定 1280×800 满屏最大化）
  - VM 205：`AutoStart-WeChat` → `C:\Program Files\Tencent\Weixin\Weixin.exe`
  - VM 206：`AutoStart-QQ` → `C:\Program Files\Tencent\QQNT\QQ.exe`（2026-12-03 已装官方 QQ 9.9.37 并加 Defender 排除）
- **`vminput` 滚轮与拖拽升级（2026-12-03）**：修复了 [`scripts/vminput.py`](../scripts/vminput.py) 中 `scroll` 发送 `wheel-down`/`wheel-up` 时按下与抬起零间隔被 USB HID 轮询周期吞掉的问题（加入 30–50ms 间隔，实测 Bambu Studio 自定义耗材子菜单滚轮正常），同时支持 `scroll [X Y] N` 和 `drag X1 Y1 X2 Y2`，已同步至 pve2 与 pve3 的 `/usr/local/bin/vminput`。
- **克隆新托管机标准流程**：在 pve2 执行 `qm clone 900 <新VMID> --name <名称> --full 1` → 启动后 SSH 到 `auto@192.168.1.59` 更换 `MachineGuid`、改计算机名、用 `netsh` 改静态 IP 并重启即可（注意每次只启动一台未改 IP 的新克隆机，避免 `.59` 冲突）。

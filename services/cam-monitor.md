# 家庭看护 AI 实时监控平台（Dokploy + go2rtc + Gemini Decision 1）

2026-12-08 新建，同日重构为模块化工程并迁移至家里 **Dokploy（VM 200，`192.168.1.50`）** 托管，代码位于本仓库 [`apps/cam-monitor/`](../apps/cam-monitor/)。原 `home-jump` 上的旧单文件服务已停用释放跳板机资源。

## 部署与运行架构

| 组件 | 地址 / 路径 | 说明 |
|---|---|---|
| 网页访问入口 | **`http://192.168.1.50:8089`** | 仅内网访问，30 天表单 Cookie 登录（账号 `tianxing`，密码见 [../credentials.md](../credentials.md)），兼容桌面/iPhone/老款 iPad Safari |
| Dokploy 项目 | `http://192.168.1.50:3000` → 项目 `home-care` → Compose `cam-monitor` | 关联本仓库 `git@github.com:sngths/homelab.git`（只读 Deploy Key `homelab-deploy-ro`），Compose 路径 `./apps/cam-monitor/docker-compose.yml`，环境变量存于 Dokploy 面板 |
| `go2rtc`（容器） | `127.0.0.1:1984`（`network_mode: host`，**局域网不可直连**） | 宿主机直连小米摄像头 MISS UDP，API/RTSP/WebRTC 仅监听 `127.0.0.1`，彻底关闭无密码裸露端口；通过 [`Dockerfile.go2rtc`](../apps/cam-monitor/Dockerfile.go2rtc) 与 [`go2rtc-patch/xiaomi-auto-refresh.patch`](../apps/cam-monitor/go2rtc-patch/xiaomi-auto-refresh.patch) 修复上游小米云 7 天 `serviceToken` 过期返回 `401` 后不自动续期的 Bug（含并发 CAS 防重登与 `passToken` 滚动回写） |
| 持久化数据目录 | `192.168.1.50:/srv/cam-monitor/` | `go2rtc/go2rtc.yaml`（含小米会话与双流配置）、`data/{events.db,config.json,snaps/}`，随 VM 200 每日 03:00 自动增量备份至 PBS |
| 软路由美区代理 | `192.168.1.1:1072` (SOCKS5) / `:1073` (HTTP) | PassWall 独立 Socks 实例（`美国LA-优化-GPT`，`vuEei4aQ`），专供 Google Gemini API |

## 摄像头与分房规则

两台小米智能摄像机 3 Pro 云台版（`chuangmi.camera.061a01`，`1920×1080`），均在网页「实时监控 & 分房规则」内独立配置灵敏度、冷却时间、预设模板与自定义 JSON：

| 流名 | 房间 | 摄像头 IP / DID | 专属检测重点 |
|---|---|---|---|
| `cam2` | **客厅** | `192.168.1.232` / `1144665184` | 宝宝在场、大人/奶奶陪护、宝宝独自、`living_activity`（陪玩/喂饭/独自玩耍/做家务/休息）、`door_or_fridge_open`（冰箱/厨房/入户门敞开）、`safety_alert`（攀爬/危险物/跌倒/烟火） |
| `living_room` | **主卧** | `192.168.1.137` / `1109320556` | 适配白天与夜间红外：宝宝在场、大人陪护、宝宝独自、`bedroom_activity`（安静睡觉/醒来活动/靠近床沿/哄睡/整理）、`bed_edge_risk`（床沿跌落风险）、`safety_alert`（跌落/蒙口鼻/爬床头柜等）；宝宝安静午睡时不误判为“宝宝独自” |

## 核心功能

1. **静止画面 0 Token + 3 秒短片省流**：每路独立本地帧差侦测（默认变动 ≥ `2.5%`，冷却 `20s`），触发后连抓 3 帧压成 `640×360` MP4 调用 `gemini-decision-1`（单次 ~700 tokens、输出 `0` tokens，默认日上限 `5000` 次/天）。
2. **24 小时语义时间线**：按房间将连续识别事件自动合并为可读活动段（主卧睡眠段支持跨静默期合并），展示 00:00–24:00 颜色条、当日 KPI（估算睡眠、大人陪护、宝宝独自次数/最久时长、安全/床沿告警）及可折叠快照。
3. **每日看护总结**：支持点击「立即生成/刷新今日日报」及每晚定时（默认 `20:30`）基于当日结构化文本数据（**0 图片**）调用 `gemini-3-flash-preview` 生成人话版《今日看护日报》（模型异常时自动回退确定性中文统计日报），存入 SQLite `daily_summaries` 表可按日期回看。
4. **推送模块（预留）**：代码已在 [`apps/cam-monitor/app/notifier.py`](../apps/cam-monitor/app/notifier.py) 预留 Home Assistant iPhone 原生通知与企业微信群机器人接口，当前默认关闭，待后续确认通道与防骚扰策略后启用。

## 代码更新与发布流程

1. 在本地修改 [`apps/cam-monitor/`](../apps/cam-monitor/) 代码并 `git commit && git push origin main`；
2. 打开家里 Dokploy（`http://192.168.1.50:3000`）进入 `home-care` → `cam-monitor` 点击 **Deploy**（命中 Docker 缓存约 15–40 秒完成热更新，`/srv/cam-monitor` 数据不受影响）。

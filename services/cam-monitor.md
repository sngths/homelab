# 客厅实时监控 AI 事件日志（go2rtc + Gemini Decision 1）

2026-12-08 新建。面向客厅小米智能摄像机 3 Pro 云台版（`chuangmi.camera.061a01`，DID `1109320556`），采用 **「go2rtc 原生小米实时流 + 本地帧差移动侦测 + Google Gemini Decision 1 并行判断 + 带登录保护的事件日志网页」** 架构。

## 核心组件与端口（均部署于 `home-jump` CT 203，`192.168.1.53`）

| 组件 | 端口 / 位置 | 说明 |
|---|---|---|
| 软路由美区代理 | `192.168.1.1:1072` (SOCKS5) / `:1073` (HTTP) | PassWall 新增独立 Socks 实例，绑定 `美国LA-优化-GPT`（`vuEei4aQ`），专供 Google API，不影响原日本 `:1070/:1071`（Jellyfin 刮削） |
| `go2rtc` (`v1.10.0`) | `http://192.168.1.53:1984`（RTSP 仅监听 `127.0.0.1:8554`） | systemd `go2rtc.service`（开机自启），配置 `/home/jump/go2rtc/go2rtc.yaml`，原生支持小米 MISS 协议（`xiaomi://`）拉取局域网实时流 |
| `cam-monitor` 日志网页 | **`http://192.168.1.53:8089`** | systemd `cam-monitor.service`（开机自启），源码 [`scripts/cam-monitor.py`](../scripts/cam-monitor.py)，配置与密钥存于 `/etc/cam-monitor.env`（`chmod 600`），账号 `tianxing`（密码见 [../credentials.md](../credentials.md)） |
| 数据与快照 | `/home/jump/cam-monitor/{events.db,config.json,snaps/}` | SQLite 事件日志 + 滚动保留最新 200 张低分辨率触发快照 |

## 工作流程与省流机制

1. **实时取帧 + 本地移动侦测（静止画面 0 Token）**：每 3 秒从 `go2rtc` 获取一帧实时 JPEG，本地用 Pillow 缩放到 `160×90` 计算像素变化比例，低于阈值（默认 `2.5%`）直接跳过、不调云端 API。
2. **双摄并行 + 短片压缩省 4 倍 Token**：同时并行监控 `cam2`（客厅，`192.168.1.232`，`1920×1080`）与 `living_room`（主卧，`192.168.1.137`，`1920×1080`）两路实时流，各自独立帧差侦测与 20 秒冷却，默认日上限 `5000` 次/天（快照滚动保留最新 400 张）。触发移动后连抓 3 帧经 `ffmpeg` 合成 3 秒 1fps `640×360` MP4，经 `http://192.168.1.1:1073` 调用 `gemini-decision-1`（内置机场出口偶发地区误判自动重试），单次耗时 ~2–4 秒、总耗 ~620–730 tokens、输出 `0 tokens`。
3. **宝宝 & 长辈看护专属 6 项并行判断**（网页内可随时编辑 JSON 自定义，日志支持按摄像头 / 仅看宝宝独自 / 仅看安全告警一键筛选）：
   - `toddler_present`（宝宝在场）
   - `adult_present`（大人/奶奶看护在场）
   - `toddler_alone`（宝宝独自在场无人看护，≥55% 琥珀色高亮）
   - `scene_activity`（场景动态：无人 / 大人陪娃 / 吃饭喂饭 / 宝宝独自玩耍 / 大人做家务 / 休息看电视）
   - `fridge_or_door_open`（冰箱门或厨房/入户门敞开）
   - `safety_alert`（宝宝攀爬桌椅/靠近危险物/独自进厨房、老人或宝宝跌倒、烟雾明火等，≥55% 红色告警高亮）
4. **隐私保护**：
   - 网页强制表单登录 + 30 天 HttpOnly Cookie（纯 ES5 兼容老款 iPad Safari）；
   - 当前实时画面与每条日志的触发快照**默认全部折叠**，点击才加载；
   - 当前为免费层试跑（AI Studio Free Tier），如决定长期盯客厅室内隐私，建议切换到 OpenRouter 付费层（`google/gemini-decision-1`，同价 `$0.10 / 1M input tokens`、不用于训练）。

## 首次绑定小米客厅摄像头

1. 浏览器打开 `http://192.168.1.53:1984/add.html`；
2. 点击左侧 **Xiaomi**，登录小米账号（如弹验证码按提示确认）；
3. 在设备列表中找到 **小米智能摄像机3 Pro 云台版（客厅）**，流名填 `living_room` 后点击 **add**；
4. 回到 `http://192.168.1.53:8089`，刷新即自动识别 `living_room` 并开始实时监控与日志记录。

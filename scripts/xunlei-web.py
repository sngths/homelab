#!/usr/bin/env python3
"""极简迅雷批量磁力投递与隐私保护 Web 服务（运行在 home-jump，监听 :8088）。

隐私与核心特性：
  1. 网页表单登录 + 30 天 HttpOnly Cookie 免重复登录（同时兼容 HTTP Basic Auth，账号密码通过环境变量 XUNLEI_WEB_USER / XUNLEI_WEB_PASS 配置）。
  2. 网页打开默认折叠画面与文件列表，绝不自动拉取截图或文件名。
  3. 平时 VM 209 迅雷保持最小化隐藏（PVE 控制台仅见空白桌面）；投递任务时自动唤出、解析后点击「立即下载」，
     完成后自动重新最小化隐藏；主动展开查看画面时支持远程点击，关闭页面或空闲 60 秒后后台自动隐藏。
"""
import base64
import hashlib
import hmac
import http.cookies
import http.server
import json
import mimetypes
import os
import re
import secrets
import shlex
import socket
import socketserver
import struct
import subprocess
import threading
import time
import urllib.parse

PORT = int(os.environ.get("XUNLEI_WEB_PORT", "8088"))
AUTH_USER = os.environ.get("XUNLEI_WEB_USER", "tianxing")
AUTH_PASS = os.environ.get("XUNLEI_WEB_PASS", "")
AUTO_HIDE_SEC = int(os.environ.get("XUNLEI_AUTO_HIDE_SEC", "180"))
IDLE_STOP_SEC = int(os.environ.get("XUNLEI_IDLE_STOP_SEC", "1200"))
NOVNC_DIR = os.environ.get("XUNLEI_NOVNC_DIR", "/usr/share/novnc")
SESSION_COOKIE = "xl_session"
SESSION_MAX_AGE = 30 * 86400
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

PVE2 = "root@192.168.1.2"
VM_IP = "192.168.1.60"
VM_SSH = f"auto@{VM_IP}"
VMID = "209"
SSH_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "ConnectTimeout=8",
]

OP_LOCK = threading.Lock()
VNC_LOCK = threading.Lock()
VNC_TICKETS = {}          # ticket -> expire_ts
ACTIVE_VNC_SOCKS = set()  # currently open websocket client sockets
LAST_VNC_CLOSED_TS = 0.0
LAST_LOG = []
WINDOW_SHOWN = False
LAST_VIEW_TS = 0.0
LAST_ACTIVE_TS = time.time()


def add_log(msg):
    ts = time.strftime("%H:%M:%S")
    LAST_LOG.append(f"[{ts}] {msg}")
    if len(LAST_LOG) > 40:
        del LAST_LOG[:-40]


def run_ssh(target, cmd, timeout=45):
    return subprocess.run(
        ["ssh"] + SSH_OPTS + [target, cmd],
        capture_output=True, text=True, errors="replace", timeout=timeout,
    )


def vm_ps(script, timeout=30):
    full = "$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script
    b = base64.b64encode(full.encode("utf-16-le")).decode()
    return run_ssh(VM_SSH, f"powershell -NoProfile -EncodedCommand {b}", timeout=timeout)


def pve_vminput(args, timeout=45):
    cmd = f"vminput {VMID} " + " ".join(shlex.quote(a) for a in args)
    return run_ssh(PVE2, cmd, timeout=timeout)


def set_xunlei_window(mode):
    """mode: 'show' | 'hide'"""
    global WINDOW_SHOWN, LAST_VIEW_TS
    task = "xl-show" if mode == "show" else "xl-hide"
    vm_ps(f"Start-ScheduledTask -TaskName '{task}'; Start-Sleep -Milliseconds 1200", timeout=20)
    if mode == "show":
        WINDOW_SHOWN = True
        LAST_VIEW_TS = time.time()
    else:
        WINDOW_SHOWN = False
        LAST_VIEW_TS = 0.0


def close_all_vnc():
    with VNC_LOCK:
        socks = list(ACTIVE_VNC_SOCKS)
    for s in socks:
        try:
            s.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            s.close()
        except Exception:
            pass


def auto_hide_watchdog():
    """后台守护：
    1. 若有 VNC 连接但超过 AUTO_HIDE_SEC 无任何键鼠操作，自动断开并最小化隐藏迅雷；
    2. 若所有 VNC 已断开超过 5 秒且迅雷窗口仍显示，自动最小化恢复空白桌面；
    3. 非 VNC 模式下超过 AUTO_HIDE_SEC 无访问同样自动隐藏。
    """
    global WINDOW_SHOWN, LAST_VNC_CLOSED_TS
    while True:
        time.sleep(3)
        now = time.time()
        with VNC_LOCK:
            active_cnt = len(ACTIVE_VNC_SOCKS)
            closed_ts = LAST_VNC_CLOSED_TS
            # 顺手清理过期 ticket
            for tk in [k for k, exp in VNC_TICKETS.items() if exp < now]:
                VNC_TICKETS.pop(tk, None)

        if not WINDOW_SHOWN:
            continue

        should_hide = False
        reason = ""
        if active_cnt > 0:
            if LAST_VIEW_TS > 0 and (now - LAST_VIEW_TS > AUTO_HIDE_SEC):
                close_all_vnc()
                should_hide = True
                reason = f"实时桌面空闲超过 {AUTO_HIDE_SEC} 秒，已断开并隐藏迅雷"
        else:
            if closed_ts > 0 and (now - closed_ts > 5):
                should_hide = True
                reason = "实时桌面已关闭，已自动最小化隐藏迅雷"
            elif LAST_VIEW_TS > 0 and (now - LAST_VIEW_TS > AUTO_HIDE_SEC):
                should_hide = True
                reason = f"空闲超过 {AUTO_HIDE_SEC} 秒，已自动最小化隐藏迅雷"

        if should_hide and OP_LOCK.acquire(blocking=False):
            try:
                with VNC_LOCK:
                    still_none = len(ACTIVE_VNC_SOCKS) == 0
                if WINDOW_SHOWN and still_none:
                    set_xunlei_window("hide")
                    LAST_VNC_CLOSED_TS = 0.0
                    add_log(reason)
            except Exception:
                pass
            finally:
                OP_LOCK.release()


def take_shot_bytes():
    r = pve_vminput(["shot"], timeout=25)
    m = re.search(r"===SHOT===([A-Za-z0-9+/=\s]+?)===END===", r.stdout)
    if not m:
        raise RuntimeError(f"截屏失败: {r.stderr or r.stdout[-300:]}")
    return base64.b64decode(re.sub(r"\s+", "", m.group(1)))


def probe_xunlei_pixels():
    py = r"""
import json, socket
from PIL import Image
s = socket.socket(socket.AF_UNIX)
s.connect('/var/run/qemu-server/209.qmp')
f = s.makefile('rw'); f.readline()
def cmd(n, a=None):
    f.write(json.dumps({'execute': n, **({'arguments': a} if a else {})}) + '\n'); f.flush()
    while True:
        r = json.loads(f.readline())
        if 'return' in r or 'error' in r: return r
cmd('qmp_capabilities')
cmd('screendump', {'filename': '/tmp/xl-probe.ppm'})
im = Image.open('/tmp/xl-probe.ppm').convert('RGB')
pts = {
    'backdrop': im.getpixel((150, 120)),
    'big_dl_btn': im.getpixel((875, 703)),
    'small_dl_btn': im.getpixel((865, 478)),
}
print(json.dumps(pts))
"""
    b = base64.b64encode(py.encode()).decode()
    r = run_ssh(PVE2, f"echo {b} | base64 -d | python3", timeout=20)
    return json.loads(r.stdout.strip().splitlines()[-1])


def is_modal_open(pts):
    """迅雷弹出任意模态框（新建任务/BT解析中/任务已存在）时，背景主窗口 (150,120) 会被半透明灰幕压暗。"""
    r, g, b = pts.get("backdrop", (255, 255, 255))
    return (r + g + b) / 3.0 < 220


def is_dark_btn(rgb):
    r, g, b = rgb
    return r < 75 and g < 85 and b < 105


def is_blue_btn(rgb):
    r, g, b = rgb
    return b > 170 and r < 80


def extract_links(raw_text):
    links = []
    seen = set()
    for line in raw_text.splitlines():
        s = line.strip()
        if not s:
            continue
        matches = re.findall(r"(?:magnet:\?[^\s]+|ed2k://[^\s]+|thunder://[^\s]+|https?://[^\s]+)", s, re.I)
        for c in matches:
            if c not in seen:
                seen.add(c)
                links.append(c)
    return links


def is_xunlei_running():
    r = vm_ps("if (Get-Process thunder,DownloadSDKServer -EA SilentlyContinue) { 'UP' } else { 'DOWN' }", timeout=15)
    return "UP" in r.stdout


def stop_xunlei():
    global WINDOW_SHOWN, LAST_VIEW_TS
    close_all_vnc()
    vm_ps("Get-Process thunder,DownloadSDKServer,xllite,ThunderStart -EA SilentlyContinue | Stop-Process -Force -EA SilentlyContinue; 'STOPPED'", timeout=20)
    WINDOW_SHOWN = False
    LAST_VIEW_TS = 0.0


def archive_and_inspect():
    """在 pve2 上原子巡检：
    1. 把 /mnt/nas-qb/xunlei 中已完全下载完毕（无 .xltd、且超过 90 秒无写入）的项秒移至「已完成/」（同盘 rename 0 拷贝，物理切断迅雷拿旧文件做种/PCDN）；
       - 若目录含正片大视频 (>=200MB)，自动清理其中的垃圾推广文件（<50MB 小广告视频、推广图片、.url/.html/.txt/.torrent）；
       - 若目录含 .torrent 但没有任何 >=100MB 文件（仅下到广告空壳），不误归档进「已完成/」；
       - 若「已完成/」下已存在同名目录（如补下 part2），自动将新正片合并移入并清理空源目录；
    2. 统计剩余未完成 .xltd 数量；
    3. 读取 tap209i0 的 tx_bytes（宿主机发往 VM 209 = VM 209 真实下行 RX）。
    """
    py = r"""
import json, os, shutil, time
root = '/mnt/nas-qb/xunlei'
done_dir = os.path.join(root, '已完成')
os.makedirs(done_dir, exist_ok=True)
now = time.time()
moved = []
cleaned_ads = 0
xltd_count = 0

SKIP_EXT = ('.xltd', '.cfg', '.torrent', '.tmp', '.part', '.aria2')
VIDEO_EXT = ('.mp4', '.mkv', '.avi', '.mov', '.wmv', '.ts', '.m2ts', '.rmvb', '.flv', '.iso')
JUNK_EXT = ('.url', '.html', '.htm', '.txt', '.torrent', '.mht', '.chm', '.apk', '.exe', '.lnk')
IMG_EXT = ('.jpg', '.jpeg', '.png', '.gif', '.bmp', '.webp')

def is_junk_file(fn, sz):
    low = fn.lower()
    if any(low.endswith(ext) for ext in JUNK_EXT):
        return True
    if any(low.endswith(ext) for ext in IMG_EXT) and sz < 10 * 1048576:
        return True
    if any(low.endswith(ext) for ext in VIDEO_EXT) and sz < 50 * 1048576:
        return True
    return False

def clean_dir_ads(dirpath):
    removed = 0
    has_main = False
    all_files = []
    for dp, _, fns in os.walk(dirpath):
        for fn in fns:
            fp = os.path.join(dp, fn)
            try:
                sz = os.path.getsize(fp)
            except OSError:
                continue
            all_files.append((fp, fn, sz))
            if sz >= 200 * 1048576:
                has_main = True
    if not has_main:
        return 0
    for fp, fn, sz in all_files:
        if is_junk_file(fn, sz):
            try:
                os.remove(fp)
                removed += 1
            except OSError:
                pass
    return removed

for name in sorted(os.listdir(root)):
    if name in ('已完成', '.', '..') or name.startswith('.'):
        continue
    p = os.path.join(root, name)
    try:
        if os.path.isdir(p):
            has_xltd = False
            has_torrent = False
            max_file_size = 0
            latest = os.stat(p).st_mtime
            file_cnt = 0
            for dp, _, fns in os.walk(p):
                for fn in fns:
                    fp = os.path.join(dp, fn)
                    low = fn.lower()
                    try:
                        st = os.stat(fp)
                        if st.st_mtime > latest:
                            latest = st.st_mtime
                        fsz = st.st_size
                    except OSError:
                        fsz = 0
                    if low.endswith('.xltd') or low.endswith('.xltd.cfg'):
                        has_xltd = True
                        xltd_count += 1
                    elif low.endswith('.torrent'):
                        has_torrent = True
                    else:
                        file_cnt += 1
                        if fsz > max_file_size:
                            max_file_size = fsz
            # 防止把只下到几十 MB 广告的 BT 空壳误归档为已完成
            if has_torrent and max_file_size < 100 * 1048576:
                continue
            if (not has_xltd) and file_cnt > 0 and (now - latest > 90):
                cleaned_ads += clean_dir_ads(p)
                dst = os.path.join(done_dir, name)
                if not os.path.exists(dst):
                    os.rename(p, dst)
                    moved.append(name)
                elif os.path.isdir(dst):
                    # 同名目录已存在（例如补下 part2）：将新文件合并移入并清理空源目录
                    merged_any = False
                    for fn in os.listdir(p):
                        sp = os.path.join(p, fn)
                        tp = os.path.join(dst, fn)
                        if os.path.isfile(sp):
                            if is_junk_file(fn, os.path.getsize(sp)) or os.path.exists(tp):
                                try:
                                    os.remove(sp)
                                except OSError:
                                    pass
                            else:
                                os.rename(sp, tp)
                                merged_any = True
                    try:
                        if not os.listdir(p):
                            os.rmdir(p)
                    except OSError:
                        pass
                    if merged_any:
                        moved.append(name + '(合并)')
        else:
            low = name.lower()
            if low.endswith('.xltd') or low.endswith('.xltd.cfg'):
                xltd_count += 1
                continue
            if any(low.endswith(ext) for ext in SKIP_EXT):
                continue
            if os.path.exists(p + '.xltd') or os.path.exists(p + '.bt.xltd') or os.path.exists(p + '.emule.xltd'):
                continue
            st = os.stat(p)
            if st.st_size > 0 and (now - st.st_mtime > 90):
                dst = os.path.join(done_dir, name)
                if not os.path.exists(dst):
                    os.rename(p, dst)
                    moved.append(name)
    except OSError:
        pass

rx_bytes = 0
try:
    with open('/sys/class/net/tap209i0/statistics/tx_bytes') as f:
        rx_bytes = int(f.read().strip())
except OSError:
    pass

print(json.dumps({'moved': moved, 'cleaned_ads': cleaned_ads, 'xltd_count': xltd_count, 'vm_rx_bytes': rx_bytes}, ensure_ascii=False))
"""
    b = base64.b64encode(py.encode()).decode()
    r = run_ssh(PVE2, f"echo {b} | base64 -d | python3", timeout=25)
    return json.loads(r.stdout.strip().splitlines()[-1])


def idle_stop_watchdog():
    """后台精准守护（每 60 秒）：
    1. 自动把已下完的旧文件秒移进「已完成/」物理断粮（防止迅雷拿已下完文件跑 PCDN）；
    2. 全部 .xltd 已消失（所有任务下完）且距最近用户操作 >= 2 分钟 & 网卡下行 < 50 KB/s → 自动停止迅雷（真正 0 上传）；
    3. 仍有 .xltd 未完成时，只要真实网卡下行 >= 15 KB/s 绝不停止；仅连续 IDLE_STOP_SEC（默认 20 分钟）下行 < 15 KB/s（彻底断种死链）才停。
    """
    global LAST_ACTIVE_TS
    prev_rx = None
    prev_ts = 0.0
    stall_sec = 0

    while True:
        time.sleep(60)
        now = time.time()
        try:
            info = archive_and_inspect()
        except Exception:
            continue

        moved = info.get("moved") or []
        cleaned_ads = int(info.get("cleaned_ads") or 0)
        if moved:
            ad_note = f"，顺手清理 {cleaned_ads} 个垃圾广告文件" if cleaned_ads else ""
            add_log(f"已自动移出 {len(moved)} 项至「已完成/」（防后台做种上传{ad_note}）")

        cur_rx = info.get("vm_rx_bytes", 0)
        rx_kbps = 0.0
        if prev_rx is not None and prev_ts > 0 and now > prev_ts and cur_rx >= prev_rx:
            rx_kbps = (cur_rx - prev_rx) / (now - prev_ts) / 1024.0
        prev_rx, prev_ts = cur_rx, now

        if IDLE_STOP_SEC <= 0:
            continue

        with VNC_LOCK:
            if len(ACTIVE_VNC_SOCKS) > 0:
                LAST_ACTIVE_TS = now
                stall_sec = 0
                continue

        if not OP_LOCK.acquire(blocking=False):
            continue
        try:
            if not is_xunlei_running():
                stall_sec = 0
                continue

            xltd_cnt = info.get("xltd_count", 0)
            if xltd_cnt == 0:
                # 所有下载任务已 100% 完成
                if (now - LAST_ACTIVE_TS >= 120) and rx_kbps < 50.0:
                    stop_xunlei()
                    stall_sec = 0
                    add_log("全部下载任务已完成，已自动停止迅雷（0 上传）")
            else:
                # 仍有未完成任务：只要真实下载 >= 15 KB/s 就绝不打断
                if rx_kbps >= 15.0 or (now - LAST_ACTIVE_TS < 180):
                    stall_sec = 0
                else:
                    stall_sec += 60
                    if stall_sec >= IDLE_STOP_SEC:
                        stop_xunlei()
                        stall_sec = 0
                        add_log(f"剩余 {xltd_cnt} 个任务连续 {IDLE_STOP_SEC // 60} 分钟无下载速率（<{rx_kbps:.1f} KB/s），已自动暂停停止迅雷（0 上传）")
        except Exception:
            pass
        finally:
            OP_LOCK.release()


def ensure_xunlei_running():
    global LAST_ACTIVE_TS
    LAST_ACTIVE_TS = time.time()
    r = vm_ps("if (Get-Process thunder -EA SilentlyContinue) { 'UP' } else { Start-ScheduledTask -TaskName 'AutoStart-Xunlei'; 'STARTING' }")
    if "STARTING" in r.stdout:
        add_log("迅雷未运行，已触发启动并等待就绪...")
        time.sleep(8)


def push_links_to_xunlei(links, keep_visible=False):
    with OP_LOCK:
        ensure_xunlei_running()
        was_shown = WINDOW_SHOWN
        add_log(f"唤出迅雷并开始投递 {len(links)} 条链接...")
        set_xunlei_window("show")

        # 1. 若上次有残留未关闭的新建弹窗，先按 Esc 关掉，防止旧任务累积成任务组
        pts0 = probe_xunlei_pixels()
        if is_modal_open(pts0):
            add_log("检测到迅雷存在未关闭弹窗，先关闭清理...")
            pve_vminput(["seq", "click 941 105", "wait 0.8"], timeout=20)
            pts0 = probe_xunlei_pixels()
            if is_modal_open(pts0):
                pve_vminput(["seq", "key esc", "wait 0.8"], timeout=20)

        payload = "\r\n".join(links)
        b64 = base64.b64encode(payload.encode("utf-8")).decode()

        ps = (
            f"[IO.File]::WriteAllBytes('C:\\ProgramData\\xl-clip.txt', [Convert]::FromBase64String('{b64}'));"
            "Start-ScheduledTask -TaskName 'xl-clip';"
            "Start-Sleep -Milliseconds 1200;"
            "'CLIP_OK'"
        )
        r = vm_ps(ps, timeout=25)
        if "CLIP_OK" not in r.stdout:
            if not (keep_visible or was_shown):
                set_xunlei_window("hide")
            raise RuntimeError(f"写入剪贴板失败: {r.stderr or r.stdout}")

        # 2. 等待最多 4.5 秒检测迅雷剪贴板监视是否已弹出模态窗口（含「正在努力获取种子文件」阶段）
        #    一旦检测到模态窗口已弹出，绝不再执行备用点击，彻底杜绝误戳文件列表第 1 行取消勾选！
        modal_opened = False
        for _ in range(3):
            time.sleep(1.5)
            pts = probe_xunlei_pixels()
            if is_modal_open(pts) or is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"]):
                modal_opened = True
                break

        if not modal_opened:
            add_log("未自动弹出新建窗口，手动打开新建任务并粘贴链接（安全顶部坐标）...")
            # 注意：顶部链接输入框坐标为 (640, 180)，绝不能点击 y=355（该处是展开后的 BT 文件列表第 1 行！）
            pve_vminput([
                "seq",
                "click 836 33", "wait 0.7",
                "click 800 88", "wait 0.8",
                "click 640 180", "wait 0.3",
                "key ctrl-a", "key ctrl-v", "wait 1.2",
            ], timeout=45)

            pts = probe_xunlei_pixels()
            if (not (is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"]))) and (
                is_dark_btn(pts["small_dl_btn"]) or is_blue_btn(pts["small_dl_btn"])
            ):
                pve_vminput(["seq", "click 865 478", "wait 1.2"], timeout=25)

        # 3. 耐心等待磁力解析完毕（最多 30 秒），仅点击底部「立即下载」(875, 703)
        clicked = False
        for i in range(20):
            pts = probe_xunlei_pixels()
            if is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"]):
                add_log(f"磁力解析完成（第 {i+1} 次检测），点击「立即下载」")
                pve_vminput(["seq", "click 875 703", "wait 2.5"], timeout=25)
                clicked = True
                break
            time.sleep(1.5)

        # 检查是否弹出「任务已存在」等二次确认框
        dup_warn = False
        if clicked:
            pts_after = probe_xunlei_pixels()
            if is_modal_open(pts_after):
                dup_warn = True
                add_log("提示：迅雷仍有弹窗未关闭（可能是重复任务提示），请按需展开画面确认")

        if not (keep_visible or was_shown):
            time.sleep(1.0)
            set_xunlei_window("hide")
            add_log("投递完成，已自动将迅雷最小化隐藏回空白桌面")

        if clicked and not dup_warn:
            return {"ok": True, "count": len(links), "message": f"已安全提交 {len(links)} 条链接并开始下载（迅雷已自动隐藏回后台）！"}
        if clicked and dup_warn:
            return {"ok": True, "count": len(links), "message": f"已提交 {len(links)} 条链接，但检测到迅雷仍有弹窗（可能是重复任务），可展开桌面确认。"}
        return {
            "ok": False,
            "count": len(links),
            "message": "链接已提交进迅雷，但 30 秒内未检测到「立即下载」亮起，可点击下方「展开迅雷实时桌面」人工确认。",
        }


def list_nas_files():
    py = r"""
import json, os
root = '/mnt/nas-qb/xunlei'
done_dir = os.path.join(root, '已完成')
items = []

def scan_dir(base, tag):
    if not os.path.isdir(base):
        return
    for name in os.listdir(base):
        if name in ('已完成', '.', '..') or name.startswith('.') or name.lower().endswith('.torrent'):
            continue
        p = os.path.join(base, name)
        try:
            st = os.stat(p)
            latest_m = st.st_mtime
            if os.path.isdir(p):
                total = 0
                for dp, _, fns in os.walk(p):
                    for fn in fns:
                        fp = os.path.join(dp, fn)
                        try:
                            fst = os.stat(fp)
                            total += fst.st_size
                            if fst.st_mtime > latest_m:
                                latest_m = fst.st_mtime
                        except OSError:
                            pass
                size = total
                kind = 'dir'
            else:
                size = st.st_size
                kind = 'file'
            items.append({'name': f'[{tag}] {name}', 'size': size, 'mtime': int(latest_m), 'kind': kind})
        except OSError:
            pass

scan_dir(root, '下载中')
scan_dir(done_dir, '已完成')
items.sort(key=lambda x: -x['mtime'])
print(json.dumps(items[:80], ensure_ascii=False))
"""
    b = base64.b64encode(py.encode()).decode()
    r = run_ssh(PVE2, f"echo {b} | base64 -d | python3", timeout=20)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return []


HTML_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>远程下载投递 · Homelab</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --line:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#3b82f6; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }
  .wrap { max-width:1080px; margin:0 auto; padding:18px; }
  header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; margin-bottom:16px; }
  h1 { font-size:19px; margin:0; }
  .badge { font-size:12px; color:#86efac; background:#052e16; border:1px solid #166534; padding:3px 8px; border-radius:999px; margin-left:8px; font-weight:500; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin-bottom:14px; }
  textarea { width:100%; min-height:130px; background:#0b1220; color:var(--text); border:1px solid var(--line); border-radius:8px; padding:10px; font-family:ui-monospace,monospace; font-size:13px; resize:vertical; }
  .bar { display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-top:10px; }
  button { background:var(--accent); color:#fff; border:none; border-radius:8px; padding:9px 16px; font-size:14px; font-weight:600; cursor:pointer; }
  button:disabled { opacity:.5; cursor:not-allowed; }
  button.sec { background:#334155; font-weight:500; font-size:13px; padding:7px 12px; }
  button.sec:hover { background:#475569; }
  button.danger { background:#7f1d1d; font-weight:500; font-size:13px; padding:7px 12px; }
  .msg { font-size:13px; margin-top:10px; padding:10px 12px; border-radius:8px; display:none; }
  .msg.ok { display:block; background:#052e16; border:1px solid #166534; color:#86efac; }
  .msg.err { display:block; background:#451a03; border:1px solid #b45309; color:#fde68a; }
  .hidden { display:none; }
  .screen-wrap { position:relative; border:1px solid var(--line); border-radius:8px; overflow:hidden; background:#000; margin-top:10px; width:100%; padding-top:62.5%; }
  #vncScreen { position:absolute; top:0; left:0; right:0; bottom:0; width:100%; height:100%; overscroll-behavior:contain; touch-action:none; }
  #compatImg { position:absolute; top:0; left:0; width:100%; height:100%; object-fit:contain; cursor:crosshair; display:none; }
  #vncCard.pseudo-full { position:fixed; top:0; left:0; right:0; bottom:0; width:100%; height:100%; z-index:9999; margin:0; border-radius:0; border:none; background:#0b1220; display:flex; flex-direction:column; padding:10px; }
  #vncCard.pseudo-full #screenPanel { flex:1; display:flex; flex-direction:column; min-height:0; }
  #vncCard.pseudo-full .screen-wrap { flex:1; padding-top:0; height:100%; min-height:200px; }
  #vncCard:fullscreen { background:#0b1220; border:none; border-radius:0; padding:10px; display:flex; flex-direction:column; height:100vh; width:100vw; }
  #vncCard:fullscreen #screenPanel { flex:1; display:flex; flex-direction:column; min-height:0; }
  #vncCard:fullscreen .screen-wrap { flex:1; padding-top:0; height:100%; margin-top:8px; }
  .dot { display:inline-block; width:8px; height:8px; border-radius:50%; background:#64748b; margin-right:6px; vertical-align:middle; }
  .dot.on { background:#22c55e; box-shadow:0 0 6px #22c55e; }
  .dot.busy { background:#f59e0b; }
  .paste-row { display:flex; gap:8px; margin-top:8px; }
  .paste-row input { flex:1; background:#0b1220; color:var(--text); border:1px solid var(--line); border-radius:8px; padding:7px 10px; font-size:13px; outline:none; }
  .paste-row input:focus { border-color:var(--accent); }
  .hint { font-size:12px; color:var(--muted); margin-top:6px; }
  table { width:100%; border-collapse:collapse; font-size:13px; margin-top:10px; }
  th, td { text-align:left; padding:8px 6px; border-bottom:1px solid var(--line); }
  th { color:var(--muted); font-weight:500; }
  .num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
  .log { font-family:ui-monospace,monospace; font-size:12px; color:var(--muted); max-height:130px; overflow:auto; white-space:pre-wrap; background:#0b1220; padding:10px; border-radius:8px; margin-top:10px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div style="display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
      <h1>⚡ 远程批量下载投递</h1>
      <span class="badge">不限下载 · 下完秒移防做种 · 完成自动0上传</span>
    </div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;">
      <button class="sec" onclick="hideScreen()">一键隐藏迅雷</button>
      <button class="danger" onclick="stopXunleiNow()">停止迅雷(0上传)</button>
      <form method="post" action="/logout" style="margin:0;"><button type="submit" class="sec">退出登录</button></form>
    </div>
  </header>

  <div class="card">
    <div style="font-size:13px;color:var(--muted);margin-bottom:8px;">
      粘贴 1 条或多条磁力 / 下载链接（每行一条）。提交后后台自动唤出迅雷点「立即下载」，完成后自动最小化隐藏回空白桌面。
    </div>
    <textarea id="urls" placeholder="magnet:?xt=urn:btih:...&#10;magnet:?xt=urn:btih:..."></textarea>
    <div class="bar">
      <button id="btnSubmit" onclick="submitLinks()">一键推送并自动隐藏</button>
      <button class="sec" onclick="document.getElementById('urls').value=''">清空</button>
      <span id="statusText" style="font-size:13px;color:var(--muted);"></span>
    </div>
    <div id="msgBox" class="msg"></div>
  </div>

  <div class="card" id="vncCard">
    <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;">
      <div>
        <strong>迅雷实时交互桌面（默认隐藏，点击才唤出）</strong>
        <span id="vncBadge" style="font-size:12px;color:var(--muted);margin-left:8px;"><span id="vncDot" class="dot"></span><span id="vncState">未连接</span></span>
      </div>
      <div style="display:flex;gap:8px;align-items:center;">
        <button id="btnShowScreen" class="sec" onclick="showScreen()">展开迅雷实时桌面</button>
        <button id="btnHideScreen" class="danger hidden" onclick="hideScreen()">隐藏迅雷并收起</button>
      </div>
    </div>
    <div id="screenPanel" class="hidden">
      <div class="bar" style="margin-top:10px;">
        <button class="sec" onclick="toggleFullscreen()">⛶ 全屏</button>
        <button class="sec" onclick="scrollDesktop(-6)">↑ 上滚</button>
        <button class="sec" onclick="scrollDesktop(6)">↓ 下滚</button>
        <button class="sec" onclick="sendEsc()">Esc</button>
        <button class="sec" onclick="connectVnc()">重连</button>
        <button id="btnCompat" class="sec" onclick="toggleCompatMode()">切兼容模式</button>
      </div>
      <div class="screen-wrap">
        <div id="vncScreen"></div>
        <img id="compatImg" alt="兼容模式画面" onclick="onCompatClick(event)">
      </div>
      <div class="paste-row">
        <input id="pasteInput" type="text" placeholder="输入中文或文字后点发送（自动粘贴到迅雷当前输入框）" onkeydown="if(event.keyCode===13)sendPaste()">
        <button class="sec" onclick="sendPaste()">发送粘贴</button>
      </div>
      <div class="hint">电脑端支持左键/右键/双击/滚轮/拖拽/打字；iPad/手机可用上方「↑/↓ 滚动」和「⛶ 全屏」。若老设备实时流异常，点「切兼容模式」即可。关闭页面 5 秒或空闲 3 分钟自动隐藏迅雷。</div>
    </div>
  </div>

  <div class="card">
    <div style="display:flex;align-items:center;justify-content:space-between;">
      <strong>下载目录文件列表（默认隐藏）</strong>
      <div style="display:flex;gap:8px;">
        <button id="btnToggleFiles" class="sec" onclick="toggleFiles()">展开文件列表</button>
        <button id="btnRefFiles" class="sec hidden" onclick="loadFiles()">刷新</button>
      </div>
    </div>
    <div id="filesPanel" class="hidden">
      <table>
        <thead><tr><th>名称</th><th class="num">大小</th><th class="num">更新时间</th></tr></thead>
        <tbody id="fileRows"></tbody>
      </table>
      <div id="logBox" class="log"></div>
    </div>
  </div>
</div>

<script src="/novnc-rfb.js"></script>
<script>
var screenOpen = false;
var filesOpen = false;
var compatMode = false;
var compatTimer = null;
var rfb = null;
var pseudoFull = false;

window.onerror = function(msg){
  var el = document.getElementById('vncState');
  if(el) el.textContent = '页面错误: ' + msg;
};

function apiReq(method, url, bodyObj, cb){
  var xhr = new XMLHttpRequest();
  xhr.open(method, url, true);
  if(bodyObj !== null && bodyObj !== undefined){
    xhr.setRequestHeader('Content-Type', 'application/json');
  }
  xhr.onreadystatechange = function(){
    if(xhr.readyState !== 4) return;
    if(xhr.status === 401){ location.reload(); return; }
    var data = null;
    try{ data = JSON.parse(xhr.responseText || '{}'); }catch(e){ data = {ok:false, error:'响应解析失败(' + xhr.status + ')'}; }
    if(cb) cb(null, data, xhr.status);
  };
  xhr.onerror = function(){
    if(cb) cb('网络请求失败', null, 0);
  };
  xhr.send(bodyObj !== null && bodyObj !== undefined ? JSON.stringify(bodyObj) : null);
}

function fmtSize(b){
  if(b>=1073741824) return (b/1073741824).toFixed(2)+' GB';
  if(b>=1048576) return (b/1048576).toFixed(1)+' MB';
  if(b>=1024) return (b/1024).toFixed(0)+' KB';
  return b+' B';
}
function setVncState(state, cls){
  document.getElementById('vncState').textContent = state;
  var dot = document.getElementById('vncDot');
  dot.className = 'dot' + (cls ? ' ' + cls : '');
}
function stopCompat(){
  if(compatTimer){ clearInterval(compatTimer); compatTimer = null; }
  var img = document.getElementById('compatImg');
  img.style.display = 'none';
  img.removeAttribute('src');
}
function refreshCompat(){
  if(!screenOpen || !compatMode) return;
  document.getElementById('compatImg').src = '/api/shot?t=' + Date.now();
}
function startCompat(){
  disconnectVnc();
  compatMode = true;
  document.getElementById('btnCompat').textContent = '切实时模式';
  document.getElementById('vncScreen').style.display = 'none';
  document.getElementById('compatImg').style.display = 'block';
  setVncState('兼容模式 · 每2秒刷新', 'on');
  apiReq('POST', '/api/window', {mode:'show'}, function(){
    refreshCompat();
    if(compatTimer) clearInterval(compatTimer);
    compatTimer = setInterval(refreshCompat, 2000);
  });
}
function toggleCompatMode(){
  if(compatMode){
    compatMode = false;
    stopCompat();
    document.getElementById('btnCompat').textContent = '切兼容模式';
    document.getElementById('vncScreen').style.display = 'block';
    connectVnc();
  }else{
    startCompat();
  }
}
function onCompatClick(ev){
  if(!screenOpen || !compatMode) return;
  var img = ev.target;
  var rect = img.getBoundingClientRect();
  var x = Math.round((ev.clientX - rect.left) / rect.width * 1280);
  var y = Math.round((ev.clientY - rect.top) / rect.height * 800);
  setVncState('点击 (' + x + ',' + y + ')...', 'busy');
  apiReq('POST', '/api/click', {x:x, y:y}, function(){
    setTimeout(function(){ refreshCompat(); setVncState('兼容模式 · 每2秒刷新', 'on'); }, 450);
  });
}
function disconnectVnc(){
  if(rfb){
    try{ rfb.disconnect(); }catch(e){}
    rfb = null;
  }
  document.getElementById('vncScreen').innerHTML = '';
  if(!compatMode) setVncState('未连接', '');
}
function connectVnc(){
  if(compatMode){ startCompat(); return; }
  disconnectVnc();
  var RFB = (window.NoVNC && window.NoVNC.default) ? window.NoVNC.default : null;
  if(!RFB || typeof WebSocket === 'undefined'){
    setVncState('当前老设备不支持实时流，自动切换兼容模式...', 'busy');
    startCompat();
    return;
  }
  setVncState('正在唤出迅雷并连接...', 'busy');
  apiReq('POST', '/api/vnc-ticket', {}, function(err, d){
    if(err || !d || !d.ok){
      setVncState('获取连接失败: ' + (err || (d && d.error) || '未知错误'), '');
      return;
    }
    try{
      var proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      var url = proto + '//' + location.host + '/ws/vnc?ticket=' + encodeURIComponent(d.ticket);
      var container = document.getElementById('vncScreen');
      container.style.display = 'block';
      rfb = new RFB(container, url, { credentials: { password: d.vnc_pass } });
      rfb.scaleViewport = true;
      rfb.resizeSession = false;
      rfb.showDotCursor = false;
      rfb.qualityLevel = 7;
      rfb.compressionLevel = 2;
      rfb.addEventListener('connect', function(){
        setVncState('已连接 · 实时交互中', 'on');
        try{ rfb.focus(); }catch(e){}
      });
      rfb.addEventListener('disconnect', function(e){
        rfb = null;
        if(screenOpen && !compatMode){
          var clean = e && e.detail && e.detail.clean;
          setVncState(clean ? '已断开（可点重连）' : '连接中断（可点重连或切兼容模式）', '');
        }else if(!compatMode){
          setVncState('未连接', '');
        }
      });
    }catch(e){
      setVncState('实时连接异常(' + e.message + ')，改用兼容模式', '');
      startCompat();
    }
  });
}
function showScreen(){
  screenOpen = true;
  document.getElementById('screenPanel').classList.remove('hidden');
  document.getElementById('btnShowScreen').classList.add('hidden');
  document.getElementById('btnHideScreen').classList.remove('hidden');
  connectVnc();
}
function stopXunleiNow(){
  screenOpen = false;
  if(pseudoFull){ pseudoFull = false; document.getElementById('vncCard').classList.remove('pseudo-full'); }
  stopCompat();
  disconnectVnc();
  document.getElementById('screenPanel').classList.add('hidden');
  document.getElementById('btnShowScreen').classList.remove('hidden');
  document.getElementById('btnHideScreen').classList.add('hidden');
  document.getElementById('statusText').textContent = '正在停止迅雷进程...';
  apiReq('POST', '/api/stop', {}, function(err, d){
    document.getElementById('statusText').textContent = (d && d.ok) ? '迅雷已彻底停止（0 上传），下次投递自动拉起' : '停止失败';
    setTimeout(function(){ document.getElementById('statusText').textContent=''; }, 4000);
  });
}
function hideScreen(){
  screenOpen = false;
  if(pseudoFull){
    pseudoFull = false;
    document.getElementById('vncCard').classList.remove('pseudo-full');
  }
  if(document.fullscreenElement && document.exitFullscreen){
    try{ document.exitFullscreen(); }catch(e){}
  }
  stopCompat();
  disconnectVnc();
  document.getElementById('screenPanel').classList.add('hidden');
  document.getElementById('btnShowScreen').classList.remove('hidden');
  document.getElementById('btnHideScreen').classList.add('hidden');
  apiReq('POST', '/api/window', {mode:'hide'}, function(){
    document.getElementById('statusText').textContent = '已最小化隐藏迅雷';
    setTimeout(function(){ document.getElementById('statusText').textContent=''; }, 2000);
  });
}
function toggleFullscreen(){
  var card = document.getElementById('vncCard');
  if(document.fullscreenElement){
    if(document.exitFullscreen) document.exitFullscreen();
    return;
  }
  if(pseudoFull){
    pseudoFull = false;
    card.classList.remove('pseudo-full');
    return;
  }
  if(card.requestFullscreen){
    try{
      var p = card.requestFullscreen();
      if(p && p.catch){
        p.catch(function(){ pseudoFull = true; card.classList.add('pseudo-full'); });
      }
      return;
    }catch(e){}
  }
  pseudoFull = true;
  card.classList.add('pseudo-full');
}
function scrollDesktop(delta){
  apiReq('POST', '/api/scroll', {delta:delta}, function(){
    if(compatMode) setTimeout(refreshCompat, 350);
  });
}
function sendPaste(){
  var inp = document.getElementById('pasteInput');
  var txt = inp.value;
  if(!txt) return;
  apiReq('POST', '/api/paste', {text:txt}, function(err, d){
    if(!err && d && d.ok){
      inp.value = '';
      if(rfb) try{ rfb.focus(); }catch(e){}
      if(compatMode) setTimeout(refreshCompat, 500);
    }
  });
}
function submitLinks(){
  var raw = document.getElementById('urls').value.trim();
  if(!raw) return;
  var btn = document.getElementById('btnSubmit');
  var box = document.getElementById('msgBox');
  var st = document.getElementById('statusText');
  btn.disabled = true;
  st.textContent = '正在自动唤出、解析并点击立即下载（约 5~20 秒）...';
  box.className = 'msg';
  apiReq('POST', '/api/submit', {text:raw, keep_visible:screenOpen}, function(err, d){
    btn.disabled = false;
    st.textContent = '';
    if(err || !d){
      box.textContent = '请求失败：' + (err || '未知错误');
      box.className = 'msg err';
      return;
    }
    box.textContent = d.message || d.error || '完成';
    box.className = 'msg ' + (d.ok ? 'ok' : 'err');
    if(d.ok) document.getElementById('urls').value = '';
    if(compatMode) setTimeout(refreshCompat, 800);
    if(filesOpen) loadFiles();
  });
}
function sendEsc(){
  if(rfb){
    try{ rfb.sendKey(0xFF1B); rfb.focus(); return; }catch(e){}
  }
  apiReq('POST', '/api/key', {key:'esc'}, function(){
    if(compatMode) setTimeout(refreshCompat, 450);
  });
}
function toggleFiles(){
  filesOpen = !filesOpen;
  var panel = document.getElementById('filesPanel');
  var btn = document.getElementById('btnToggleFiles');
  var ref = document.getElementById('btnRefFiles');
  if(filesOpen){
    panel.classList.remove('hidden');
    ref.classList.remove('hidden');
    btn.textContent = '收起文件列表';
    loadFiles();
  }else{
    panel.classList.add('hidden');
    ref.classList.add('hidden');
    document.getElementById('fileRows').innerHTML = '';
    btn.textContent = '展开文件列表';
  }
}
function loadFiles(){
  apiReq('GET', '/api/files', null, function(err, d){
    if(err || !d) return;
    var tb = document.getElementById('fileRows');
    if(!d.files || !d.files.length){
      tb.innerHTML = '<tr><td colspan="3" style="color:var(--muted)">暂无文件</td></tr>';
    }else{
      var rows = [];
      for(var i=0; i<d.files.length; i++){
        var f = d.files[i];
        var t = new Date(f.mtime*1000).toLocaleString('zh-CN',{hour12:false});
        var icon = f.kind==='dir' ? '📁 ' : '🎬 ';
        rows.push('<tr><td>' + icon + f.name.replace(/</g,'&lt;') + '</td><td class="num">' + fmtSize(f.size) + '</td><td class="num">' + t + '</td></tr>');
      }
      tb.innerHTML = rows.join('');
    }
    if(d.logs) document.getElementById('logBox').textContent = d.logs.join('\n');
  });
}
window.addEventListener('beforeunload', function(){
  if(screenOpen){
    disconnectVnc();
    if(navigator.sendBeacon) navigator.sendBeacon('/api/hide_beacon');
  }
});
</script>
</body>
</html>
"""


LOGIN_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>远程下载 · 登录</title>
<style>
  * { box-sizing:border-box; }
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center; padding:18px;
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:#0f172a; color:#e2e8f0; }
  .box { width:100%; max-width:360px; background:#1e293b; border:1px solid #334155; border-radius:14px; padding:24px; }
  h1 { margin:0 0 6px; font-size:19px; }
  .sub { font-size:13px; color:#94a3b8; margin-bottom:18px; }
  label { display:block; font-size:13px; color:#cbd5e1; margin:12px 0 6px; }
  input { width:100%; background:#0b1220; color:#e2e8f0; border:1px solid #334155; border-radius:8px;
          padding:11px 12px; font-size:15px; outline:none; }
  input:focus { border-color:#3b82f6; }
  button { width:100%; margin-top:18px; background:#3b82f6; color:#fff; border:none; border-radius:8px;
           padding:11px; font-size:15px; font-weight:600; cursor:pointer; }
  button:hover { background:#2563eb; }
  .err { margin-top:12px; padding:9px 12px; border-radius:8px; background:#451a03; border:1px solid #b45309;
         color:#fde68a; font-size:13px; }
</style>
</head>
<body>
<form class="box" method="post" action="/login">
  <h1>⚡ 远程下载</h1>
  <div class="sub">登录一次后 30 天内免重复输入</div>
  <label for="u">账号</label>
  <input id="u" name="username" type="text" value="__DEFAULT_USER__" autocomplete="username" required>
  <label for="p">密码</label>
  <input id="p" name="password" type="password" autocomplete="current-password" autofocus required>
  __ERR_HTML__
  <button type="submit">登录</button>
</form>
</body>
</html>
"""


def _session_token():
    return hmac.new(
        AUTH_PASS.encode("utf-8"),
        f"xl-session-v1:{AUTH_USER}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _ws_pack_frame(opcode, payload: bytes) -> bytes:
    n = len(payload)
    b0 = 0x80 | (opcode & 0x0F)
    if n < 126:
        hdr = struct.pack("!BB", b0, n)
    elif n < 65536:
        hdr = struct.pack("!BBH", b0, 126, n)
    else:
        hdr = struct.pack("!BBQ", b0, 127, n)
    return hdr + payload


def _ws_read_frame(rfile):
    hdr = rfile.read(2)
    if len(hdr) < 2:
        return None
    b0, b1 = hdr[0], hdr[1]
    fin = (b0 & 0x80) != 0
    opcode = b0 & 0x0F
    masked = (b1 & 0x80) != 0
    length = b1 & 0x7F
    if length == 126:
        ext = rfile.read(2)
        if len(ext) < 2:
            return None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = rfile.read(8)
        if len(ext) < 8:
            return None
        length = struct.unpack("!Q", ext)[0]
    mask = rfile.read(4) if masked else b""
    if masked and len(mask) < 4:
        return None
    payload = rfile.read(length) if length else b""
    if len(payload) < length:
        return None
    if masked and payload:
        payload = bytes(payload[i] ^ mask[i & 3] for i in range(length))
    return fin, opcode, payload


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _is_authed(self):
        if not AUTH_PASS:
            return True
        # 1. Cookie session
        cookie_hdr = self.headers.get("Cookie", "")
        if cookie_hdr:
            c = http.cookies.SimpleCookie()
            try:
                c.load(cookie_hdr)
                if SESSION_COOKIE in c and hmac.compare_digest(c[SESSION_COOKIE].value, _session_token()):
                    return True
            except Exception:
                pass
        # 2. HTTP Basic Auth (兼容脚本/curl)
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                raw = base64.b64decode(hdr[6:].strip()).decode("utf-8", "ignore")
                u, _, p = raw.partition(":")
                if hmac.compare_digest(u, AUTH_USER) and hmac.compare_digest(p, AUTH_PASS):
                    return True
            except Exception:
                pass
        return False

    def _send_html(self, html, code=200):
        b = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _render_login(self, err="", code=200):
        err_html = f'<div class="err">{err}</div>' if err else ""
        page = LOGIN_PAGE.replace("__DEFAULT_USER__", AUTH_USER).replace("__ERR_HTML__", err_html)
        self._send_html(page, code=code)

    def _send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _serve_novnc_static(self, rel_path):
        base = os.path.realpath(NOVNC_DIR)
        rel_clean = urllib.parse.unquote(rel_path).lstrip("/")
        full = os.path.realpath(os.path.join(base, rel_clean))
        if not (full == base or full.startswith(base + os.sep)) or not os.path.isfile(full):
            return self.send_error(404)
        ext = os.path.splitext(full)[1].lower()
        ctype = {
            ".js": "application/javascript; charset=utf-8",
            ".mjs": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".html": "text/html; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".ico": "image/x-icon",
            ".woff": "font/woff",
            ".woff2": "font/woff2",
        }.get(ext) or mimetypes.guess_type(full)[0] or "application/octet-stream"
        try:
            with open(full, "rb") as f:
                data = f.read()
        except OSError:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_ws_vnc(self, query_str):
        global LAST_VIEW_TS, LAST_VNC_CLOSED_TS
        qs = urllib.parse.parse_qs(query_str)
        ticket = (qs.get("ticket") or [""])[0].strip()
        if not re.match(r"^[0-9a-f]{16}$", ticket):
            return self.send_error(403, "Invalid ticket")
        now = time.time()
        with VNC_LOCK:
            exp = VNC_TICKETS.pop(ticket, None)
        if exp is None or exp < now:
            return self.send_error(403, "Ticket expired")
        vnc_pass = ticket[:8]

        ws_key = self.headers.get("Sec-WebSocket-Key", "").strip()
        if not ws_key:
            return self.send_error(400, "Missing Sec-WebSocket-Key")

        accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
        protos = [x.strip() for x in self.headers.get("Sec-WebSocket-Protocol", "").split(",") if x.strip()]
        resp_lines = [
            "HTTP/1.1 101 Switching Protocols",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Accept: {accept}",
        ]
        if "binary" in protos:
            resp_lines.append("Sec-WebSocket-Protocol: binary")
        resp_bytes = ("\r\n".join(resp_lines) + "\r\n\r\n").encode("ascii")

        sock = self.connection
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        sock.sendall(resp_bytes)
        self.close_connection = True

        proc = subprocess.Popen(
            ["ssh"] + SSH_OPTS + ["-T", "-e", "none", PVE2, f"LC_PVE_TICKET={vnc_pass} qm vncproxy {VMID}"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
        )

        ws_send_lock = threading.Lock()
        stop_ev = threading.Event()
        with VNC_LOCK:
            ACTIVE_VNC_SOCKS.add(sock)
            LAST_VNC_CLOSED_TS = 0.0
        LAST_VIEW_TS = time.time()
        add_log("建立实时交互桌面连接（noVNC）")

        def pump_vnc_to_ws():
            fd = proc.stdout.fileno()
            try:
                while not stop_ev.is_set():
                    chunk = os.read(fd, 65536)
                    if not chunk:
                        break
                    frame = _ws_pack_frame(0x2, chunk)
                    with ws_send_lock:
                        sock.sendall(frame)
            except Exception:
                pass
            finally:
                stop_ev.set()
                try:
                    with ws_send_lock:
                        sock.sendall(_ws_pack_frame(0x8, b""))
                except Exception:
                    pass
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except Exception:
                    pass

        t_out = threading.Thread(target=pump_vnc_to_ws, daemon=True)
        t_out.start()

        try:
            frag_buf = bytearray()
            while not stop_ev.is_set():
                res = _ws_read_frame(self.rfile)
                if res is None:
                    break
                fin, opcode, payload = res
                if opcode == 0x8:  # Close
                    with ws_send_lock:
                        try:
                            sock.sendall(_ws_pack_frame(0x8, b""))
                        except Exception:
                            pass
                    break
                elif opcode == 0x9:  # Ping
                    with ws_send_lock:
                        sock.sendall(_ws_pack_frame(0xA, payload))
                    continue
                elif opcode == 0xA:  # Pong
                    continue
                elif opcode in (0x1, 0x2, 0x0):
                    if opcode != 0x0:
                        frag_buf = bytearray(payload)
                    else:
                        frag_buf.extend(payload)
                    if fin and frag_buf:
                        data = bytes(frag_buf)
                        frag_buf.clear()
                        # RFB KeyEvent(4) / PointerEvent(5) / ClientCutText(6) 刷新活跃时间
                        if data[0] in (4, 5, 6):
                            LAST_VIEW_TS = time.time()
                        proc.stdin.write(data)
                        proc.stdin.flush()
        except Exception:
            pass
        finally:
            stop_ev.set()
            try:
                proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            with VNC_LOCK:
                ACTIVE_VNC_SOCKS.discard(sock)
                if not ACTIVE_VNC_SOCKS:
                    LAST_VNC_CLOSED_TS = time.time()
            t_out.join(timeout=1.5)
            add_log("实时交互桌面连接已关闭")

    def do_GET(self):
        global LAST_VIEW_TS
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        if p == "/login":
            if self._is_authed():
                self.send_response(303)
                self.send_header("Location", "/")
                self.end_headers()
                return
            return self._render_login()
        if p == "/ws/vnc":
            # 凭 16 位一次性高熵 ticket 放行，避免老版本 iOS Safari WebSocket 不带 Cookie 导致连不上
            return self._handle_ws_vnc(parsed.query)
        if not self._is_authed():
            if p == "/":
                return self._render_login()
            return self._send_json({"ok": False, "error": "unauthorized"}, 401)
        if p == "/":
            self._send_html(HTML_PAGE)
        elif p == "/novnc-rfb.js":
            try:
                with open("/home/jump/rfb-bundle.js", "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/javascript; charset=utf-8")
                self.send_header("Cache-Control", "public, max-age=86400")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except OSError:
                self.send_error(404)
        elif p.startswith("/novnc/"):
            self._serve_novnc_static(p[len("/novnc/"):])
        elif p == "/api/shot":
            try:
                if WINDOW_SHOWN:
                    LAST_VIEW_TS = time.time()
                jpg = take_shot_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
        elif p == "/api/files":
            self._send_json({"ok": True, "files": list_nas_files(), "logs": LAST_LOG})
        else:
            self.send_error(404)

    def do_POST(self):
        global LAST_VIEW_TS
        p = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""

        if p == "/login":
            ct = self.headers.get("Content-Type", "")
            u, pw = "", ""
            if "application/json" in ct:
                try:
                    d = json.loads(body.decode("utf-8"))
                    u, pw = str(d.get("username", "")), str(d.get("password", ""))
                except Exception:
                    pass
            else:
                qs = urllib.parse.parse_qs(body.decode("utf-8", "ignore"))
                u = (qs.get("username") or [""])[0].strip()
                pw = (qs.get("password") or [""])[0].strip()
            if (not AUTH_PASS) or (hmac.compare_digest(u, AUTH_USER) and hmac.compare_digest(pw, AUTH_PASS)):
                self.send_response(303)
                self.send_header("Set-Cookie", f"{SESSION_COOKIE}={_session_token()}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_MAX_AGE}")
                self.send_header("Location", "/")
                self.end_headers()
            else:
                self._render_login("账号或密码错误，请重试", code=401)
            return

        if p == "/logout":
            self.send_response(303)
            self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")
            self.send_header("Location", "/")
            self.end_headers()
            return

        if not self._is_authed():
            return self._send_json({"ok": False, "error": "unauthorized"}, 401)

        if p == "/api/hide_beacon":
            threading.Thread(target=lambda: (OP_LOCK.acquire(), set_xunlei_window("hide"), OP_LOCK.release()), daemon=True).start()
            return self._send_json({"ok": True})

        try:
            data = json.loads((body or b"{}").decode("utf-8"))
        except Exception:
            return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)

        if p == "/api/window":
            mode = "show" if data.get("mode") == "show" else "hide"
            if mode == "hide":
                close_all_vnc()
            with OP_LOCK:
                set_xunlei_window(mode)
            add_log("唤出迅雷画面" if mode == "show" else "最小化隐藏迅雷")
            return self._send_json({"ok": True, "mode": mode})
        elif p == "/api/stop":
            with OP_LOCK:
                stop_xunlei()
            add_log("已手动停止迅雷进程（0 上传）")
            return self._send_json({"ok": True})
        elif p == "/api/vnc-ticket":
            try:
                with OP_LOCK:
                    ensure_xunlei_running()
                    set_xunlei_window("show")
                ticket = secrets.token_hex(8)
                with VNC_LOCK:
                    VNC_TICKETS[ticket] = time.time() + 30
                return self._send_json({"ok": True, "ticket": ticket, "vnc_pass": ticket[:8]})
            except Exception as e:
                return self._send_json({"ok": False, "error": str(e)}, 500)
        elif p == "/api/scroll":
            delta = max(-20, min(20, int(data.get("delta", 5))))
            x = int(data.get("x", 640))
            y = int(data.get("y", 400))
            with OP_LOCK:
                LAST_VIEW_TS = time.time()
                pve_vminput(["scroll", str(x), str(y), str(delta)], timeout=20)
            return self._send_json({"ok": True})
        elif p == "/api/paste":
            txt = str(data.get("text", ""))
            if not txt:
                return self._send_json({"ok": False, "error": "empty"}, 400)
            b64 = base64.b64encode(txt.encode("utf-8")).decode()
            with OP_LOCK:
                LAST_VIEW_TS = time.time()
                vm_ps(
                    f"[IO.File]::WriteAllBytes('C:\\ProgramData\\xl-clip.txt', [Convert]::FromBase64String('{b64}'));"
                    "Start-ScheduledTask -TaskName 'xl-clip';"
                    "Start-Sleep -Milliseconds 600;",
                    timeout=20,
                )
                pve_vminput(["key", "ctrl-v"], timeout=15)
            add_log("已粘贴文本到迅雷桌面")
            return self._send_json({"ok": True})
        elif p == "/api/submit":
            links = extract_links(data.get("text", ""))
            if not links:
                return self._send_json({"ok": False, "message": "未识别到有效链接（支持 magnet:? / thunder:// / ed2k:// / http(s)://）"}, 400)
            try:
                res = push_links_to_xunlei(links, keep_visible=bool(data.get("keep_visible")))
                return self._send_json(res)
            except Exception as e:
                add_log(f"投递异常: {e}")
                return self._send_json({"ok": False, "message": f"投递失败：{e}"}, 500)
        elif p == "/api/click":
            x, y = int(data.get("x", 0)), int(data.get("y", 0))
            with OP_LOCK:
                LAST_VIEW_TS = time.time()
                pve_vminput(["click", str(x), str(y)], timeout=20)
            add_log(f"远程点击 ({x}, {y})")
            return self._send_json({"ok": True})
        elif p == "/api/key":
            k = str(data.get("key", "esc"))
            if not re.match(r"^[a-z0-9_-]+$", k):
                return self._send_json({"ok": False, "error": "Invalid key"}, 400)
            with OP_LOCK:
                LAST_VIEW_TS = time.time()
                pve_vminput(["key", k], timeout=20)
            add_log(f"发送按键 {k}")
            return self._send_json({"ok": True})
        else:
            self.send_error(404)


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    threading.Thread(target=auto_hide_watchdog, daemon=True).start()
    threading.Thread(target=idle_stop_watchdog, daemon=True).start()
    add_log(f"迅雷隐私投递服务启动，监听 0.0.0.0:{PORT}（鉴权={'开启' if AUTH_PASS else '关闭'}，自动隐藏={AUTO_HIDE_SEC}s，闲置停止={IDLE_STOP_SEC}s）")
    ThreadedServer(("0.0.0.0", PORT), Handler).serve_forever()

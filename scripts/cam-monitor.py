#!/usr/bin/env python3
"""双摄像头家庭看护实时监控 + Google Gemini Decision 1 事件日志面板（运行在 home-jump，监听 :8089）。

架构与特性：
  1. 同时并行监控多路 go2rtc 小米摄像头实时流（默认：living_room 餐厅/冰箱 + cam2 客厅）。
  2. 每路独立 PIL 轻量像素帧差移动侦测：画面静止时 0 Token、不调用任何云端 API。
  3. 检测到动静时，连抓 3 帧经 ffmpeg 合成 3 秒 1fps 极小 MP4（~25KB），经软路由美区代理
     (http://192.168.1.1:1073) 一次性调用 gemini-decision-1 并行判断（带偶发地区抖动自动重试）。
  4. 针对「2岁内宝宝 + 奶奶白天看护」定制 6 项核心判断：宝宝在场、大人在场、宝宝独自无人看护、
     场景活动类型、冰箱/门敞开状态、幼儿/老人安全风险告警；支持按摄像头与告警类型筛选日志。
"""
import base64
import hashlib
import hmac
import http.cookies
import http.server
import io
import json
import os
import secrets
import socketserver
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from PIL import Image

PORT = int(os.environ.get("CAM_WEB_PORT", "8089"))
AUTH_USER = os.environ.get("CAM_WEB_USER", "tianxing")
AUTH_PASS = os.environ.get("CAM_WEB_PASS", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_PROXY = os.environ.get("GEMINI_PROXY", "http://192.168.1.1:1073")
GO2RTC_URL = os.environ.get("GO2RTC_URL", "http://127.0.0.1:1984")
DATA_DIR = os.environ.get("CAM_DATA_DIR", "/home/jump/cam-monitor")
DB_PATH = os.path.join(DATA_DIR, "events.db")
CFG_PATH = os.path.join(DATA_DIR, "config.json")
SNAP_DIR = os.path.join(DATA_DIR, "snaps")
SESSION_COOKIE = "cam_session"
SESSION_MAX_AGE = 30 * 86400
MAX_SNAPS = 400

DEFAULT_QUESTIONS = {
    "toddler_present": {
        "type": "noul",
        "instructions": "Is there a young child or toddler (under 2 years old) visible in the video?",
    },
    "adult_present": {
        "type": "noul",
        "instructions": "Is there an adult or elderly caregiver (such as a grandmother) visible in the video?",
    },
    "toddler_alone": {
        "type": "noul",
        "instructions": "Is a toddler/young child visible in the room WITHOUT any adult caregiver present in the frame?",
    },
    "scene_activity": {
        "type": "choice",
        "instructions": "What best describes the main activity in this home video clip?",
        "criteria": {
            "empty": "No person visible in the room.",
            "adult_with_child": "An adult is accompanying, holding, playing with, or supervising the toddler.",
            "eating_feeding": "Someone is eating at the dining table or feeding the toddler.",
            "toddler_playing_alone": "The toddler is walking, crawling, or playing alone without an adult nearby.",
            "adult_chores": "An adult is cooking, tidying up, opening the fridge, or doing chores.",
            "resting": "Someone is sitting/resting on a sofa or watching TV.",
        },
    },
    "fridge_or_door_open": {
        "type": "noul",
        "instructions": "Is a refrigerator door or an entry/kitchen door left visibly wide open?",
    },
    "safety_alert": {
        "type": "noul",
        "instructions": "Is there any safety concern for a toddler or elderly person, such as a toddler climbing near the edge of a bed/furniture/table with fall risk, approaching hazards or entering the kitchen alone, anyone falling to the floor, or visible smoke/fire?",
    },
}

DEFAULT_LABELS = {
    "cam2": "客厅",
    "living_room": "主卧",
}

DEFAULT_CFG = {
    "enabled": True,
    "streams": ["cam2", "living_room"],
    "labels": DEFAULT_LABELS,
    "poll_sec": 3.0,
    "motion_pct": 2.5,
    "cooldown_sec": 20,
    "daily_limit": 5000,
    "resolution": "low",
    "frames_per_clip": 3,
    "questions": DEFAULT_QUESTIONS,
}

CFG_LOCK = threading.Lock()
DB_LOCK = threading.Lock()
RT_LOCK = threading.Lock()
API_SEM = threading.Semaphore(2)  # 允许两路摄像头并发调用，互不阻塞

RUNTIME = {
    "available_streams": [],
    "cams": {},  # stream -> {last_diff_pct, last_poll_ts, last_frame_ok, last_error, analyzing}
}


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(SNAP_DIR, exist_ok=True)


def load_cfg():
    ensure_dirs()
    cfg = json.loads(json.dumps(DEFAULT_CFG))
    if os.path.isfile(CFG_PATH):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                # 兼容旧版单流字段
                if "streams" not in saved and saved.get("stream"):
                    saved["streams"] = [saved["stream"]]
                cfg.update(saved)
        except Exception:
            pass
    if not isinstance(cfg.get("labels"), dict):
        cfg["labels"] = dict(DEFAULT_LABELS)
    for k, v in DEFAULT_LABELS.items():
        cfg["labels"].setdefault(k, v)
    return cfg


def save_cfg(cfg):
    ensure_dirs()
    tmp = CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG_PATH)


CFG = load_cfg()


def get_cam_rt(stream):
    with RT_LOCK:
        if stream not in RUNTIME["cams"]:
            RUNTIME["cams"][stream] = {
                "last_diff_pct": 0.0,
                "last_poll_ts": 0.0,
                "last_frame_ok": False,
                "last_error": "",
                "analyzing": False,
            }
        return RUNTIME["cams"][stream]


def set_cam_rt(stream, **kw):
    with RT_LOCK:
        st = RUNTIME["cams"].setdefault(stream, {
            "last_diff_pct": 0.0,
            "last_poll_ts": 0.0,
            "last_frame_ok": False,
            "last_error": "",
            "analyzing": False,
        })
        st.update(kw)


def init_db():
    ensure_dirs()
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                day TEXT NOT NULL,
                stream TEXT NOT NULL,
                trigger_type TEXT NOT NULL,
                diff_pct REAL NOT NULL,
                latency_ms INTEGER NOT NULL,
                total_tokens INTEGER NOT NULL,
                image_tokens INTEGER NOT NULL,
                answers_json TEXT NOT NULL,
                snap_file TEXT DEFAULT '',
                error TEXT DEFAULT ''
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_day ON events(day)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC)")
        conn.commit()
        conn.close()


def db_today_stats():
    day = time.strftime("%Y-%m-%d")
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(total_tokens),0), COALESCE(AVG(latency_ms),0) FROM events WHERE day=? AND error=''",
            (day,),
        ).fetchone()
        by_cam_rows = conn.execute(
            "SELECT stream, COUNT(*) FROM events WHERE day=? AND error='' GROUP BY stream",
            (day,),
        ).fetchall()
        conn.close()
    return {
        "day": day,
        "calls": int(row[0] or 0),
        "tokens": int(row[1] or 0),
        "avg_ms": int(row[2] or 0),
        "by_cam": {r[0]: int(r[1]) for r in by_cam_rows},
    }


def db_insert_event(stream, trigger_type, diff_pct, latency_ms, total_tokens, image_tokens, answers, snap_file="", error=""):
    ts = int(time.time())
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        cur = conn.execute(
            """
            INSERT INTO events(ts, day, stream, trigger_type, diff_pct, latency_ms, total_tokens, image_tokens, answers_json, snap_file, error)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                ts, day, stream, trigger_type, round(float(diff_pct), 2),
                int(latency_ms), int(total_tokens), int(image_tokens),
                json.dumps(answers, ensure_ascii=False), snap_file, error,
            ),
        )
        eid = cur.lastrowid
        conn.commit()
        conn.close()
    cleanup_old_snaps()
    return eid


def cleanup_old_snaps():
    try:
        files = sorted(
            [os.path.join(SNAP_DIR, fn) for fn in os.listdir(SNAP_DIR) if fn.endswith(".jpg")],
            key=lambda p: os.path.getmtime(p),
            reverse=True,
        )
        for old in files[MAX_SNAPS:]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


def db_list_events(limit=100, stream_filter=""):
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        if stream_filter:
            rows = conn.execute(
                "SELECT id, ts, stream, trigger_type, diff_pct, latency_ms, total_tokens, image_tokens, answers_json, snap_file, error "
                "FROM events WHERE stream=? ORDER BY id DESC LIMIT ?",
                (stream_filter, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, ts, stream, trigger_type, diff_pct, latency_ms, total_tokens, image_tokens, answers_json, snap_file, error "
                "FROM events ORDER BY id DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        conn.close()
    out = []
    for r in rows:
        try:
            ans = json.loads(r[8] or "{}")
        except Exception:
            ans = {}
        out.append({
            "id": r[0],
            "ts": r[1],
            "stream": r[2],
            "trigger_type": r[3],
            "diff_pct": r[4],
            "latency_ms": r[5],
            "total_tokens": r[6],
            "image_tokens": r[7],
            "answers": ans,
            "has_snap": bool(r[9] and os.path.isfile(os.path.join(SNAP_DIR, r[9]))),
            "error": r[10] or "",
        })
    return out


def db_clear_events():
    with DB_LOCK:
        conn = sqlite3.connect(DB_PATH)
        conn.execute("DELETE FROM events")
        conn.commit()
        conn.close()
    try:
        for fn in os.listdir(SNAP_DIR):
            if fn.endswith(".jpg"):
                try:
                    os.remove(os.path.join(SNAP_DIR, fn))
                except OSError:
                    pass
    except OSError:
        pass


def list_go2rtc_streams():
    try:
        req = urllib.request.Request(f"{GO2RTC_URL}/api/streams", method="GET")
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        if isinstance(data, dict):
            return sorted(data.keys())
    except Exception:
        pass
    return []


def fetch_frame_jpeg(stream_name, timeout=12):
    url = f"{GO2RTC_URL}/api/frame.jpeg?src={urllib.parse.quote(stream_name)}"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
    if len(data) < 500 or not data.startswith(b"\xff\xd8"):
        raise RuntimeError("未获取到有效 JPEG 帧")
    return data


def jpeg_to_gray_small(jpg_bytes):
    im = Image.open(io.BytesIO(jpg_bytes)).convert("L").resize((160, 90), Image.BILINEAR)
    return im.tobytes()


def calc_diff_pct(prev_bytes, cur_bytes, pixel_thresh=22):
    if not prev_bytes or not cur_bytes or len(prev_bytes) != len(cur_bytes):
        return 0.0
    changed = 0
    for a, b in zip(prev_bytes, cur_bytes):
        if abs(a - b) > pixel_thresh:
            changed += 1
    return (changed * 100.0) / len(cur_bytes)


def frames_to_mp4(frames_jpg):
    with tempfile.TemporaryDirectory() as td:
        for idx, data in enumerate(frames_jpg, 1):
            with open(os.path.join(td, f"f{idx:03d}.jpg"), "wb") as f:
                f.write(data)
        out_mp4 = os.path.join(td, "clip.mp4")
        cmd = [
            "ffmpeg", "-y", "-loglevel", "error",
            "-framerate", "1",
            "-i", os.path.join(td, "f%03d.jpg"),
            "-vf", "scale=640:360:force_original_aspect_ratio=decrease,pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "30",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            out_mp4,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if r.returncode != 0 or not os.path.isfile(out_mp4):
            raise RuntimeError(f"ffmpeg 合成失败: {r.stderr[:200]}")
        with open(out_mp4, "rb") as f:
            return f.read()


def call_gemini_decision(media_bytes, mime_type, media_type, questions, resolution="low"):
    if not GEMINI_API_KEY:
        raise RuntimeError("未配置 GEMINI_API_KEY")
    payload = {
        "model": "gemini-decision-1",
        "input": [
            {
                "type": media_type,
                "data": base64.b64encode(media_bytes).decode("ascii"),
                "mime_type": mime_type,
                "resolution": resolution,
            }
        ],
        "questions": questions,
    }
    last_err = None
    body = None
    latency_ms = 0
    for attempt in range(3):
        handlers = []
        if GEMINI_PROXY:
            handlers.append(urllib.request.ProxyHandler({"https": GEMINI_PROXY, "http": GEMINI_PROXY}))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/decisions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-goog-api-key": GEMINI_API_KEY,
                "Content-Type": "application/json",
                "Connection": "close",
            },
            method="POST",
        )
        t0 = time.time()
        try:
            with opener.open(req, timeout=30) as resp:
                body = json.loads(resp.read().decode("utf-8", "ignore"))
                latency_ms = int((time.time() - t0) * 1000)
                break
        except urllib.error.HTTPError as e:
            err_txt = e.read().decode("utf-8", "ignore")[:300]
            last_err = RuntimeError(f"Gemini API HTTP {e.code}: {err_txt}")
            if attempt < 2 and (e.code >= 500 or "location is not supported" in err_txt.lower()):
                time.sleep(1.0)
                continue
            raise last_err
        except Exception as e:
            last_err = e
            if attempt < 2:
                time.sleep(1.0)
                continue
            raise
    if body is None:
        raise last_err or RuntimeError("Gemini API 调用失败")
    usage = body.get("usage") or {}
    total_tokens = int(usage.get("total_tokens") or 0)
    img_tokens = 0
    for m in usage.get("input_tokens_by_modality") or []:
        if m.get("modality") in ("image", "video"):
            img_tokens += int(m.get("tokens") or 0)
    return body.get("answers") or {}, latency_ms, total_tokens, img_tokens


def save_thumb_jpeg(jpg_bytes, prefix="snap"):
    im = Image.open(io.BytesIO(jpg_bytes)).convert("RGB")
    im.thumbnail((640, 360))
    fname = f"{prefix}_{int(time.time())}_{secrets.token_hex(3)}.jpg"
    im.save(os.path.join(SNAP_DIR, fname), format="JPEG", quality=75)
    return fname


def run_analysis(stream_name, first_frame_jpg, trigger_type, diff_pct):
    with API_SEM:
        set_cam_rt(stream_name, analyzing=True)
        try:
            with CFG_LOCK:
                n_frames = max(1, min(6, int(CFG.get("frames_per_clip", 3))))
                resolution = CFG.get("resolution", "low")
                if resolution not in ("low", "medium", "high"):
                    resolution = "low"
                questions = CFG.get("questions") or DEFAULT_QUESTIONS
                daily_limit = int(CFG.get("daily_limit", 5000))

            stats = db_today_stats()
            if trigger_type != "manual" and stats["calls"] >= daily_limit:
                msg = f"已达今日调用上限 ({daily_limit} 次)，暂停自动调用"
                set_cam_rt(stream_name, last_error=msg)
                return {"ok": False, "error": msg}

            frames = [first_frame_jpg]
            for _ in range(n_frames - 1):
                time.sleep(0.9)
                try:
                    frames.append(fetch_frame_jpeg(stream_name, timeout=10))
                except Exception:
                    break

            mid_jpg = frames[len(frames) // 2]
            snap_file = save_thumb_jpeg(mid_jpg, prefix=stream_name)

            if len(frames) >= 2:
                mp4 = frames_to_mp4(frames)
                answers, latency_ms, total_tokens, img_tokens = call_gemini_decision(
                    mp4, "video/mp4", "video", questions, resolution=resolution
                )
            else:
                answers, latency_ms, total_tokens, img_tokens = call_gemini_decision(
                    mid_jpg, "image/jpeg", "image", questions, resolution=resolution
                )

            eid = db_insert_event(
                stream=stream_name,
                trigger_type=trigger_type,
                diff_pct=diff_pct,
                latency_ms=latency_ms,
                total_tokens=total_tokens,
                image_tokens=img_tokens,
                answers=answers,
                snap_file=snap_file,
                error="",
            )
            set_cam_rt(stream_name, last_error="")
            return {
                "ok": True,
                "id": eid,
                "stream": stream_name,
                "latency_ms": latency_ms,
                "total_tokens": total_tokens,
                "answers": answers,
            }
        except Exception as e:
            err = str(e)
            set_cam_rt(stream_name, last_error=err)
            db_insert_event(stream_name, trigger_type, diff_pct, 0, 0, 0, {}, snap_file="", error=err)
            return {"ok": False, "error": err}
        finally:
            set_cam_rt(stream_name, analyzing=False)


WORKERS = {}  # stream -> Thread


def camera_worker(stream):
    prev_gray = None
    last_trigger_ts = 0.0
    while True:
        with CFG_LOCK:
            enabled = bool(CFG.get("enabled", True))
            active_streams = list(CFG.get("streams") or [])
            poll_sec = max(1.0, min(60.0, float(CFG.get("poll_sec", 3.0))))
            motion_pct = max(0.2, min(80.0, float(CFG.get("motion_pct", 2.5))))
            cooldown_sec = max(5, min(3600, int(CFG.get("cooldown_sec", 20))))

        with RT_LOCK:
            avail = list(RUNTIME["available_streams"])

        if (not enabled) or (stream not in active_streams) or (stream not in avail):
            set_cam_rt(stream, last_frame_ok=False)
            prev_gray = None
            time.sleep(3.0)
            continue

        try:
            jpg = fetch_frame_jpeg(stream, timeout=12)
            gray = jpeg_to_gray_small(jpg)
            diff_pct = calc_diff_pct(prev_gray, gray) if prev_gray is not None else 0.0
            prev_gray = gray
            now = time.time()
            set_cam_rt(stream, last_diff_pct=round(diff_pct, 2), last_poll_ts=now, last_frame_ok=True)

            if diff_pct >= motion_pct and (now - last_trigger_ts >= cooldown_sec):
                last_trigger_ts = now
                run_analysis(stream, jpg, "motion", diff_pct)
        except Exception as e:
            set_cam_rt(stream, last_frame_ok=False, last_error=f"取帧失败: {e}")
            time.sleep(5.0)
            continue

        time.sleep(poll_sec)


def supervisor_loop():
    while True:
        avail = list_go2rtc_streams()
        with RT_LOCK:
            RUNTIME["available_streams"] = avail
        for s in avail:
            get_cam_rt(s)
            if s not in WORKERS or not WORKERS[s].is_alive():
                t = threading.Thread(target=camera_worker, args=(s,), daemon=True)
                WORKERS[s] = t
                t.start()
        time.sleep(5.0)


def _session_token():
    return hmac.new(
        AUTH_PASS.encode("utf-8"),
        f"cam-session-v1:{AUTH_USER}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


LOGIN_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>家庭看护 AI 监控日志 · 登录</title>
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
  .err { margin-top:12px; padding:9px 12px; border-radius:8px; background:#451a03; border:1px solid #b45309;
         color:#fde68a; font-size:13px; }
</style>
</head>
<body>
<form class="box" method="post" action="/login">
  <h1>📷 家庭看护 AI 监控日志</h1>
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


HTML_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>家庭看护 AI 监控日志 · 双摄并行</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --line:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#3b82f6; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }
  .wrap { max-width:1120px; margin:0 auto; padding:18px; }
  header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; margin-bottom:14px; }
  h1 { font-size:19px; margin:0; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:15px; margin-bottom:14px; }
  .cams-grid { display:flex; flex-wrap:wrap; gap:12px; margin-bottom:12px; }
  .cam-card { flex:1; min-width:270px; background:#0b1220; border:1px solid var(--line); border-radius:10px; padding:12px; }
  .stats { display:flex; flex-wrap:wrap; gap:10px; margin-top:10px; }
  .stat { flex:1; min-width:130px; background:#0b1220; border:1px solid var(--line); border-radius:10px; padding:10px 12px; }
  .stat .k { font-size:12px; color:var(--muted); }
  .stat .v { font-size:17px; font-weight:700; margin-top:4px; font-variant-numeric:tabular-nums; }
  .bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; }
  button { background:var(--accent); color:#fff; border:none; border-radius:8px; padding:7px 13px; font-size:13px; font-weight:600; cursor:pointer; }
  button:disabled { opacity:.5; cursor:not-allowed; }
  button.sec { background:#334155; font-weight:500; }
  button.sec.active { background:#2563eb; color:#fff; }
  button.ok { background:#15803d; }
  button.danger { background:#991b1b; }
  select, input[type=number] { background:#0b1220; color:var(--text); border:1px solid var(--line); border-radius:7px; padding:6px 9px; font-size:13px; }
  textarea { width:100%; min-height:220px; background:#0b1220; color:#cbd5e1; border:1px solid var(--line); border-radius:8px; padding:10px; font-family:ui-monospace,monospace; font-size:12px; }
  .dot { display:inline-block; width:9px; height:9px; border-radius:50%; background:#64748b; margin-right:6px; vertical-align:middle; }
  .dot.on { background:#22c55e; box-shadow:0 0 6px #22c55e; }
  .dot.err { background:#ef4444; }
  .hidden { display:none; }
  .ev { border:1px solid var(--line); background:#0b1220; border-radius:10px; padding:12px; margin-top:10px; }
  .ev.alert { border-color:#dc2626; background:#230c0c; }
  .ev.alone { border-color:#d97706; background:#221606; }
  .ev-head { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; font-size:13px; }
  .ev-time { font-weight:700; font-variant-numeric:tabular-nums; }
  .ev-meta { font-size:12px; color:var(--muted); }
  .tags { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
  .tag { font-size:12px; padding:3px 8px; border-radius:999px; background:#1e293b; border:1px solid #334155; }
  .tag.yes { background:#052e16; border-color:#166534; color:#86efac; }
  .tag.warn { background:#450a0a; border-color:#dc2626; color:#fca5a5; font-weight:700; }
  .tag.amber { background:#451a03; border-color:#d97706; color:#fcd34d; font-weight:700; }
  .tag.info { background:#172554; border-color:#1d4ed8; color:#93c5fd; }
  .tag.cam { background:#312e81; border-color:#4f46e5; color:#c7d2fe; font-weight:600; }
  .snap-img { max-width:100%; border-radius:8px; border:1px solid var(--line); margin-top:10px; display:block; }
  .field { display:inline-flex; align-items:center; gap:5px; font-size:13px; color:#cbd5e1; }
  .errline { color:#fca5a5; font-size:12px; margin-top:6px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>📷 家庭看护 AI 实时监控（双摄像头）</h1>
      <div style="font-size:12px;color:var(--muted);margin-top:3px;">Gemini Decision 1 · 宝宝 & 长辈看护模式 · 静止画面 0 Token</div>
    </div>
    <div class="bar">
      <button id="btnToggle" class="ok" onclick="toggleEnable()">暂停全部监控</button>
      <form method="post" action="/logout" style="margin:0;"><button type="submit" class="sec">退出</button></form>
    </div>
  </header>

  <div class="card">
    <div id="camsGrid" class="cams-grid">加载摄像头状态中...</div>
    <div class="bar">
      <span class="field">灵敏度(%): <input id="inMotion" type="number" step="0.5" min="0.5" max="50" style="width:66px"></span>
      <span class="field">冷却(秒): <input id="inCool" type="number" min="5" max="600" style="width:66px"></span>
      <span class="field">日上限: <input id="inLimit" type="number" min="10" max="9900" style="width:76px"></span>
      <span class="field">清晰度:
        <select id="selRes">
          <option value="low">low (~66t/帧)</option>
          <option value="medium">medium (~66t/帧)</option>
          <option value="high">high (~280t/帧)</option>
        </select>
      </span>
      <button class="sec" onclick="saveBasicCfg()">保存参数</button>
    </div>
    <div class="stats">
      <div class="stat"><div class="k">今日总调用 / 日上限</div><div class="v" id="stCalls">-</div></div>
      <div class="stat"><div class="k">各摄像头今日调用</div><div class="v" id="stByCam" style="font-size:14px;">-</div></div>
      <div class="stat"><div class="k">今日 Token（输出=0）</div><div class="v" id="stTokens">-</div></div>
      <div class="stat"><div class="k">平均判断耗时</div><div class="v" id="stMs">-</div></div>
    </div>
  </div>

  <div class="card">
    <div class="bar" style="justify-content:space-between;">
      <div class="bar">
        <strong>事件时间轴日志</strong>
        <button id="fltAll" class="sec active" onclick="setFilter('all')">全部</button>
        <button id="fltCam2" class="sec" onclick="setFilter('cam2')">客厅</button>
        <button id="fltLiving" class="sec" onclick="setFilter('living_room')">主卧</button>
        <button id="fltAlone" class="sec" onclick="setFilter('alone')">仅看宝宝独自</button>
        <button id="fltAlert" class="sec" onclick="setFilter('alert')">仅看安全告警</button>
      </div>
      <div class="bar">
        <button class="sec" onclick="loadEvents()">刷新</button>
        <button class="sec" onclick="toggleQuestions()">自定义 AI 问题</button>
        <button class="danger" onclick="clearEvents()">清空日志</button>
      </div>
    </div>
    <div id="qPanel" class="hidden" style="margin-top:10px;">
      <div style="font-size:12px;color:var(--muted);margin-bottom:6px;">编辑 Gemini Decision 1 的 questions JSON：</div>
      <textarea id="qEditor"></textarea>
      <div class="bar" style="margin-top:8px;">
        <button onclick="saveQuestions()">保存问题配置</button>
        <button class="sec" onclick="toggleQuestions()">收起</button>
      </div>
    </div>
    <div id="eventsBox" style="margin-top:8px;">加载中...</div>
  </div>
</div>

<script>
var curCfg = null;
var qOpen = false;
var expandedSnaps = {};
var previewStreams = {};
var curFilter = 'all';

var ACT_MAP = {
  empty: '无人',
  adult_with_child: '👨‍👩‍👧 大人陪娃',
  eating_feeding: '🍼 吃饭/喂饭',
  toddler_playing_alone: '👶 宝宝独自玩耍',
  adult_chores: '🧹 大人做家务',
  resting: '🛋️ 休息看电视',
  walking: '走动经过',
  sitting_resting: '坐着休息',
  working_chores: '整理/家务',
  entering_leaving: '进门/出门'
};

function apiReq(method, url, bodyObj, cb){
  var xhr = new XMLHttpRequest();
  xhr.open(method, url, true);
  if(bodyObj !== null && bodyObj !== undefined) xhr.setRequestHeader('Content-Type', 'application/json');
  xhr.onreadystatechange = function(){
    if(xhr.readyState !== 4) return;
    if(xhr.status === 401){ location.reload(); return; }
    var d = null;
    try{ d = JSON.parse(xhr.responseText || '{}'); }catch(e){ d = {ok:false, error:'HTTP ' + xhr.status}; }
    if(cb) cb(null, d);
  };
  xhr.onerror = function(){ if(cb) cb('网络错误', null); };
  xhr.send(bodyObj !== null && bodyObj !== undefined ? JSON.stringify(bodyObj) : null);
}

function fmtTime(ts){
  return new Date(ts * 1000).toLocaleString('zh-CN', {hour12:false});
}

function camLabel(stream){
  if(curCfg && curCfg.labels && curCfg.labels[stream]) return curCfg.labels[stream];
  return stream;
}

function setFilter(f){
  curFilter = f;
  var map = {all:'fltAll', living_room:'fltLiving', cam2:'fltCam2', alone:'fltAlone', alert:'fltAlert'};
  for(var k in map){
    var el = document.getElementById(map[k]);
    if(el) el.className = 'sec' + (k === f ? ' active' : '');
  }
  loadEvents();
}

function toggleStreamEnabled(stream){
  if(!curCfg) return;
  var list = (curCfg.streams || []).slice();
  var idx = list.indexOf(stream);
  if(idx >= 0) list.splice(idx, 1);
  else list.push(stream);
  apiReq('POST', '/api/config', {streams: list}, function(){ refreshStatus(); });
}

function togglePreview(stream){
  previewStreams[stream] = !previewStreams[stream];
  refreshStatus();
}

function manualCheck(stream){
  apiReq('POST', '/api/check_now', {stream: stream}, function(){
    refreshStatus();
    loadEvents();
  });
}

function refreshStatus(){
  apiReq('GET', '/api/status', null, function(err, d){
    if(err || !d || !d.ok) return;
    curCfg = d.config;
    var rt = d.runtime;
    var st = d.today;
    var avail = rt.available_streams || [];
    var enabledList = curCfg.streams || [];

    var gridHtml = [];
    for(var i=0; i<avail.length; i++){
      var s = avail[i];
      var crt = (rt.cams && rt.cams[s]) ? rt.cams[s] : {};
      var isOn = curCfg.enabled && enabledList.indexOf(s) >= 0;
      var dotCls = !isOn ? '' : (crt.last_frame_ok ? 'on' : 'err');
      var stText = !isOn ? '已暂停' : (crt.analyzing ? 'AI 分析中...' : (crt.last_frame_ok ? ('实时监控中 · 变动 ' + crt.last_diff_pct + '%') : '拉流重试中...'));
      var h = '<div class="cam-card">';
      h += '<div class="bar" style="justify-content:space-between;">';
      h += '<div><span class="dot ' + dotCls + '"></span><strong>' + camLabel(s) + '</strong> <span style="font-size:12px;color:var(--muted)">(' + s + ')</span></div>';
      h += '<label style="font-size:12px;color:#cbd5e1;cursor:pointer;"><input type="checkbox" ' + (enabledList.indexOf(s)>=0 ? 'checked' : '') + ' onchange="toggleStreamEnabled(\'' + s + '\')"> 启用</label>';
      h += '</div>';
      h += '<div style="font-size:12px;color:var(--muted);margin-top:6px;">' + stText + '</div>';
      if(crt.last_error) h += '<div class="errline">' + crt.last_error.replace(/</g,'&lt;') + '</div>';
      h += '<div class="bar" style="margin-top:8px;">';
      h += '<button style="padding:5px 10px;font-size:12px;" onclick="manualCheck(\'' + s + '\')">立即抓拍检测</button>';
      h += '<button class="sec" style="padding:5px 10px;font-size:12px;" onclick="togglePreview(\'' + s + '\')">' + (previewStreams[s] ? '收起画面' : '预览实时帧') + '</button>';
      h += '</div>';
      if(previewStreams[s]){
        h += '<img class="snap-img" src="/api/live_frame?stream=' + encodeURIComponent(s) + '&t=' + Date.now() + '">';
      }
      h += '</div>';
      gridHtml.push(h);
    }
    document.getElementById('camsGrid').innerHTML = gridHtml.length ? gridHtml.join('') : '<div style="color:var(--muted);font-size:13px;">未检测到 go2rtc 摄像头流</div>';

    if(document.activeElement.id !== 'inMotion') document.getElementById('inMotion').value = curCfg.motion_pct;
    if(document.activeElement.id !== 'inCool') document.getElementById('inCool').value = curCfg.cooldown_sec;
    if(document.activeElement.id !== 'inLimit') document.getElementById('inLimit').value = curCfg.daily_limit;
    if(document.activeElement.id !== 'selRes') document.getElementById('selRes').value = curCfg.resolution;

    var btnT = document.getElementById('btnToggle');
    btnT.textContent = curCfg.enabled ? '暂停全部监控' : '启动全部监控';
    btnT.className = curCfg.enabled ? 'ok' : 'sec';

    document.getElementById('stCalls').textContent = st.calls + ' / ' + curCfg.daily_limit;
    var bcParts = [];
    for(var j=0; j<avail.length; j++){
      var sn = avail[j];
      bcParts.push(camLabel(sn) + ': ' + ((st.by_cam && st.by_cam[sn]) ? st.by_cam[sn] : 0));
    }
    document.getElementById('stByCam').textContent = bcParts.join(' · ') || '-';
    var estUsd = (st.tokens / 1000000.0 * 0.10).toFixed(4);
    document.getElementById('stTokens').textContent = st.tokens.toLocaleString() + ' ($' + estUsd + ')';
    document.getElementById('stMs').textContent = st.avg_ms ? (st.avg_ms + ' ms') : '-';
  });
}

function renderEvent(ev){
  var ans = ev.answers || {};
  var isAlert = (ans.safety_alert && ans.safety_alert.noul >= 0.55) || (ans.abnormal_alert && ans.abnormal_alert.noul >= 0.55);
  var isAlone = ans.toddler_alone && ans.toddler_alone.noul >= 0.55;
  var cls = isAlert ? ' alert' : (isAlone ? ' alone' : '');
  var html = '<div class="ev' + cls + '">';
  html += '<div class="ev-head"><div><span class="tag cam">' + camLabel(ev.stream) + '</span> ';
  html += '<span class="ev-time">' + fmtTime(ev.ts) + '</span> ';
  html += '<span class="tag info">' + (ev.trigger_type === 'manual' ? '手动抓拍' : ('移动 ' + ev.diff_pct + '%')) + '</span> ';
  html += '<span class="ev-meta">' + ev.latency_ms + 'ms · ' + ev.total_tokens + ' tokens</span></div>';
  if(ev.has_snap){
    var open = !!expandedSnaps[ev.id];
    html += '<button class="sec" style="padding:4px 9px;font-size:12px;" onclick="toggleSnap(' + ev.id + ')">' + (open ? '收起快照' : '查看快照') + '</button>';
  }
  html += '</div>';

  if(ev.error){
    html += '<div class="errline">错误：' + ev.error.replace(/</g, '&lt;') + '</div>';
  }else{
    html += '<div class="tags">';
    for(var k in ans){
      if(!ans.hasOwnProperty(k)) continue;
      var a = ans[k];
      if(a.type === 'noul'){
        var pct = Math.round((a.noul || 0) * 100);
        var tcls = '';
        var label = k;
        if(k === 'toddler_present'){ label = pct >= 50 ? '👶 宝宝在场' : '无宝宝'; if(pct >= 55) tcls = 'yes'; }
        else if(k === 'adult_present'){ label = pct >= 50 ? '👵 大人看护' : '无大人'; if(pct >= 55) tcls = 'yes'; }
        else if(k === 'toddler_alone'){ label = pct >= 55 ? '🚨 宝宝独自在场' : '非独自'; if(pct >= 55) tcls = 'amber'; }
        else if(k === 'fridge_or_door_open'){ label = pct >= 55 ? '🚪 冰箱/门开着' : '门正常'; if(pct >= 55) tcls = 'amber'; }
        else if(k === 'safety_alert' || k === 'abnormal_alert'){ label = pct >= 55 ? '⚠️ 安全告警' : '安全正常'; if(pct >= 55) tcls = 'warn'; }
        else if(k === 'has_person'){ label = pct >= 50 ? '👤 有人' : '无人'; if(pct >= 55) tcls = 'yes'; }
        else if(k === 'lights_on'){ label = pct >= 50 ? '💡 开灯/亮屏' : '暗/关灯'; if(pct >= 55) tcls = 'yes'; }
        else if(k === 'pet_present'){ label = pct >= 50 ? '🐾 有宠物' : '无宠物'; if(pct >= 55) tcls = 'yes'; }
        html += '<span class="tag ' + tcls + '">' + label + ' ' + pct + '%</span>';
      }else if(a.type === 'choice'){
        var ch = a.choice || '-';
        var cpct = Math.round((a.confidence || 0) * 100);
        var cname = ACT_MAP[ch] || ch;
        html += '<span class="tag info">' + cname + ' ' + cpct + '%</span>';
      }else if(a.type === 'score'){
        html += '<span class="tag">' + k + ': ' + (a.score !== undefined ? a.score : '-') + '</span>';
      }
    }
    html += '</div>';
  }
  if(ev.has_snap && expandedSnaps[ev.id]){
    html += '<img class="snap-img" src="/api/snap/' + ev.id + '">';
  }
  html += '</div>';
  return html;
}

function loadEvents(){
  var q = '/api/events?limit=100';
  if(curFilter === 'living_room' || curFilter === 'cam2') q += '&stream=' + encodeURIComponent(curFilter);
  apiReq('GET', q, null, function(err, d){
    if(err || !d || !d.ok) return;
    var evs = d.events || [];
    var filtered = [];
    for(var i=0; i<evs.length; i++){
      var ev = evs[i];
      var ans = ev.answers || {};
      if(curFilter === 'alert'){
        if(!((ans.safety_alert && ans.safety_alert.noul >= 0.55) || (ans.abnormal_alert && ans.abnormal_alert.noul >= 0.55))) continue;
      }else if(curFilter === 'alone'){
        if(!(ans.toddler_alone && ans.toddler_alone.noul >= 0.55)) continue;
      }
      filtered.push(ev);
    }
    var box = document.getElementById('eventsBox');
    if(!filtered.length){
      box.innerHTML = '<div style="color:var(--muted);font-size:13px;padding:12px 0;">当前筛选条件下暂无事件日志</div>';
      return;
    }
    var parts = [];
    for(var j=0; j<filtered.length; j++) parts.push(renderEvent(filtered[j]));
    box.innerHTML = parts.join('');
  });
}

function toggleSnap(id){
  expandedSnaps[id] = !expandedSnaps[id];
  loadEvents();
}

function toggleEnable(){
  if(!curCfg) return;
  apiReq('POST', '/api/config', {enabled: !curCfg.enabled}, function(){ refreshStatus(); });
}

function saveBasicCfg(){
  apiReq('POST', '/api/config', {
    motion_pct: parseFloat(document.getElementById('inMotion').value) || 2.5,
    cooldown_sec: parseInt(document.getElementById('inCool').value, 10) || 20,
    daily_limit: parseInt(document.getElementById('inLimit').value, 10) || 5000,
    resolution: document.getElementById('selRes').value
  }, function(){ refreshStatus(); });
}

function toggleQuestions(){
  qOpen = !qOpen;
  var p = document.getElementById('qPanel');
  if(qOpen){
    p.classList.remove('hidden');
    if(curCfg) document.getElementById('qEditor').value = JSON.stringify(curCfg.questions, null, 2);
  }else{
    p.classList.add('hidden');
  }
}

function saveQuestions(){
  try{
    var q = JSON.parse(document.getElementById('qEditor').value);
    apiReq('POST', '/api/config', {questions: q}, function(err, d){
      if(d && d.ok){ toggleQuestions(); refreshStatus(); }
      else alert('保存失败');
    });
  }catch(e){
    alert('JSON 格式错误：' + e.message);
  }
}

function clearEvents(){
  if(!confirm('确定清空所有历史事件日志与快照吗？')) return;
  apiReq('POST', '/api/clear', {}, function(){ expandedSnaps = {}; loadEvents(); refreshStatus(); });
}

refreshStatus();
loadEvents();
setInterval(function(){ refreshStatus(); loadEvents(); }, 5000);
</script>
</body>
</html>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _is_authed(self):
        if not AUTH_PASS:
            return True
        cookie_hdr = self.headers.get("Cookie", "")
        if cookie_hdr:
            c = http.cookies.SimpleCookie()
            try:
                c.load(cookie_hdr)
                if SESSION_COOKIE in c and hmac.compare_digest(c[SESSION_COOKIE].value, _session_token()):
                    return True
            except Exception:
                pass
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
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        p = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        if p == "/login":
            if self._is_authed():
                self.send_response(303)
                self.send_header("Location", "/")
                self.end_headers()
                return
            return self._render_login()
        if not self._is_authed():
            if p == "/":
                return self._render_login()
            return self._send_json({"ok": False, "error": "unauthorized"}, 401)

        if p == "/":
            self._send_html(HTML_PAGE)
        elif p == "/api/status":
            with CFG_LOCK:
                cfg_copy = json.loads(json.dumps(CFG))
            with RT_LOCK:
                rt_copy = json.loads(json.dumps(RUNTIME))
            self._send_json({
                "ok": True,
                "config": cfg_copy,
                "runtime": rt_copy,
                "today": db_today_stats(),
            })
        elif p == "/api/events":
            sf = (qs.get("stream") or [""])[0].strip()
            lim = min(300, max(10, int((qs.get("limit") or ["100"])[0])))
            self._send_json({"ok": True, "events": db_list_events(lim, sf)})
        elif p == "/api/live_frame":
            stream = (qs.get("stream") or [""])[0].strip()
            if not stream:
                with CFG_LOCK:
                    st_list = CFG.get("streams") or []
                stream = st_list[0] if st_list else ""
            if not stream:
                return self._send_json({"ok": False, "error": "暂无可用流"}, 404)
            try:
                jpg = fetch_frame_jpeg(stream, timeout=12)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
        elif p.startswith("/api/snap/"):
            eid_str = p[len("/api/snap/"):].strip()
            if not eid_str.isdigit():
                return self.send_error(404)
            with DB_LOCK:
                conn = sqlite3.connect(DB_PATH)
                row = conn.execute("SELECT snap_file FROM events WHERE id=?", (int(eid_str),)).fetchone()
                conn.close()
            if not row or not row[0]:
                return self.send_error(404)
            fp = os.path.join(SNAP_DIR, os.path.basename(row[0]))
            if not os.path.isfile(fp):
                return self.send_error(404)
            with open(fp, "rb") as f:
                jpg = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("Content-Length", str(len(jpg)))
            self.end_headers()
            self.wfile.write(jpg)
        else:
            self.send_error(404)

    def do_POST(self):
        p = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""

        if p == "/login":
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

        try:
            data = json.loads((body or b"{}").decode("utf-8"))
        except Exception:
            data = {}

        if p == "/api/config":
            with CFG_LOCK:
                for k in ("enabled", "streams", "labels", "poll_sec", "motion_pct", "cooldown_sec", "daily_limit", "resolution", "frames_per_clip", "questions"):
                    if k in data:
                        CFG[k] = data[k]
                save_cfg(CFG)
            return self._send_json({"ok": True})
        elif p == "/api/check_now":
            stream = str(data.get("stream") or "").strip()
            if not stream:
                with CFG_LOCK:
                    sl = CFG.get("streams") or []
                stream = sl[0] if sl else ""
            if not stream:
                return self._send_json({"ok": False, "error": "未指定摄像头流"}, 400)
            try:
                jpg = fetch_frame_jpeg(stream, timeout=12)
            except Exception as e:
                return self._send_json({"ok": False, "error": f"取帧失败: {e}"}, 500)
            res = run_analysis(stream, jpg, "manual", 0.0)
            return self._send_json(res, 200 if res.get("ok") else 500)
        elif p == "/api/clear":
            db_clear_events()
            return self._send_json({"ok": True})
        else:
            self.send_error(404)


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    init_db()
    threading.Thread(target=supervisor_loop, daemon=True).start()
    ThreadedServer(("0.0.0.0", PORT), Handler).serve_forever()

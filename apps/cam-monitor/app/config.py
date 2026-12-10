"""配置管理、分房规则预设与运行时状态。"""
import copy
import json
import os
import threading
import time

PORT = int(os.environ.get("CAM_WEB_PORT", "8089"))
AUTH_USER = os.environ.get("CAM_WEB_USER", "tianxing")
AUTH_PASS = os.environ.get("CAM_WEB_PASS", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_PROXY = os.environ.get("GEMINI_PROXY", "http://192.168.1.1:1073")
GEMINI_SUMMARY_MODEL = os.environ.get("GEMINI_SUMMARY_MODEL", "gemini-3-flash-preview")
GO2RTC_URL = os.environ.get("GO2RTC_URL", "http://go2rtc:1984")
DATA_DIR = os.environ.get("CAM_DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "events.db")
CFG_PATH = os.path.join(DATA_DIR, "config.json")
SNAP_DIR = os.path.join(DATA_DIR, "snaps")
STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")

SESSION_COOKIE = "cam_session"
SESSION_MAX_AGE = 30 * 86400
MAX_SNAPS = int(os.environ.get("CAM_MAX_SNAPS", "600"))

# ── 分房规则预设 ──────────────────────────────────────────────────────────────
LIVING_ROOM_QUESTIONS = {
    "toddler_present": {
        "type": "noul",
        "instructions": "Is there a young child or toddler (under 2 years old) visible in the living room video?",
    },
    "adult_present": {
        "type": "noul",
        "instructions": "Is there an adult or elderly caregiver (such as a grandmother) visible in the living room video?",
    },
    "toddler_alone": {
        "type": "noul",
        "instructions": "Is a toddler/young child visible in the living room with NO adult anywhere in the frame? Answer no if any adult is visible anywhere in the room (even standing farther away or doing chores).",
    },
    "living_activity": {
        "type": "choice",
        "instructions": "What best describes the main activity in this living room video clip?",
        "criteria": {
            "empty": "No person visible in the room.",
            "adult_with_child": "An adult is accompanying, holding, playing with, or supervising the toddler.",
            "eating_feeding": "Someone is eating at the dining table or feeding the toddler.",
            "toddler_playing_alone": "The toddler is walking, crawling, or playing alone without an adult nearby.",
            "adult_chores": "An adult is cooking, tidying up, opening the fridge, or doing household chores.",
            "resting": "Someone is sitting/resting on a sofa or watching TV.",
        },
    },
    "door_or_fridge_open": {
        "type": "noul",
        "instructions": "Is a refrigerator door, kitchen door, or apartment entry door left visibly wide open?",
    },
    "safety_alert": {
        "type": "noul",
        "instructions": "Is there an actual safety danger in the living room, such as a toddler climbing onto chairs/tables/cabinets with fall risk, touching power outlets/hot objects/sharp items, entering the kitchen alone, anyone falling to the floor, or visible smoke/fire? Answer no for normal safe playing on the floor/mat or when an adult is safely holding/supervising the toddler.",
    },
}

BEDROOM_QUESTIONS = {
    "toddler_present": {
        "type": "noul",
        "instructions": "Is there a young child or toddler (under 2 years old) visible in the master bedroom (on the bed or floor, including infrared night vision)?",
    },
    "adult_present": {
        "type": "noul",
        "instructions": "Is there an adult or elderly caregiver visible in the master bedroom?",
    },
    "toddler_alone": {
        "type": "noul",
        "instructions": "Is the toddler awake and visible in the master bedroom with NO adult anywhere in the frame? Answer no if an adult is also visible in the room, or if the toddler is calmly sleeping.",
    },
    "toddler_sleeping": {
        "type": "noul",
        "instructions": "Is the toddler lying down sleeping or dozing calmly on the bed (including under a blanket or in infrared night vision)? Answer YES even if an adult is lying next to, holding, or gently patting the sleeping toddler.",
    },
    "bedroom_activity": {
        "type": "choice",
        "instructions": "What best describes the main activity in this master bedroom video clip (works in daylight or infrared night vision)?",
        "criteria": {
            "empty": "No person visible in the bedroom.",
            "toddler_sleeping": "The toddler is lying still and sleeping calmly on the bed (alone or next to an adult).",
            "toddler_awake_moving": "The toddler is awake, rolling over, sitting up, crawling, or playing on the bed/floor.",
            "toddler_near_edge": "The toddler is standing on the bed, crawling near the edge of the bed, or trying to climb off the bed.",
            "adult_soothing": "An adult is holding, patting, changing, feeding, or accompanying the toddler in the bedroom.",
            "adult_tidying": "An adult is making the bed, getting clothes, or resting alone without the toddler active.",
        },
    },
    "bed_edge_risk": {
        "type": "noul",
        "instructions": "Is an UNSUPERVISED toddler (with no adult holding or standing right next to them) dangerously close to the edge of the bed, standing up on the bed, or trying to climb off the bed with fall risk? Answer no if an adult is right next to or holding the toddler.",
    },
    "safety_alert": {
        "type": "noul",
        "instructions": "Is there an urgent safety danger in the bedroom, such as a toddler falling off the bed, heavy blanket/pillow completely covering the toddler's face, climbing onto nightstands/windowsills, an elderly person falling, or visible smoke/fire? Answer no for normal sleeping or an adult safely caring for the toddler.",
    },
}

GENERAL_QUESTIONS = copy.deepcopy(LIVING_ROOM_QUESTIONS)

ROOM_PRESETS = {
    "living_room": {
        "name": "客厅看护模板",
        "questions": LIVING_ROOM_QUESTIONS,
    },
    "bedroom": {
        "name": "主卧睡眠/防跌落模板",
        "questions": BEDROOM_QUESTIONS,
    },
    "general": {
        "name": "通用室内模板",
        "questions": GENERAL_QUESTIONS,
    },
}

DEFAULT_ROOMS = {
    "cam2": {
        "label": "客厅",
        "preset": "living_room",
        "enabled": True,
        "poll_sec": 3.0,
        "motion_pct": 2.5,
        "cooldown_sec": 20,
        "questions": copy.deepcopy(LIVING_ROOM_QUESTIONS),
    },
    "living_room": {
        "label": "主卧",
        "preset": "bedroom",
        "enabled": True,
        "poll_sec": 3.0,
        "motion_pct": 2.5,
        "cooldown_sec": 20,
        "questions": copy.deepcopy(BEDROOM_QUESTIONS),
    },
}

DEFAULT_CFG = {
    "enabled": True,
    "daily_limit": 5000,
    "resolution": "low",
    "frames_per_clip": 3,
    "summary_hour": "20:30",
    "summary_use_ai": True,
    "notifications": {
        "enabled": False,
        "home_mode": False,
        "quiet_hours": "22:00-07:30",
        "alone_confirm_min": 2,
        "channels": {
            "ha": {
                "enabled": False,
                "url": "http://192.168.1.1:8123",
                "token": "",
                "service": "notify/mobile_app_tianxing",
            },
            "wecom": {
                "enabled": False,
                "webhook": "",
            },
        },
    },
    "rooms": copy.deepcopy(DEFAULT_ROOMS),
}

CFG_LOCK = threading.Lock()
RT_LOCK = threading.Lock()
API_SEM = threading.Semaphore(2)

RUNTIME = {
    "available_streams": [],
    "cams": {},
    "latest_frames": {},  # stream -> (ts, jpg_bytes)
}


def set_latest_frame(stream, jpg_bytes, ts):
    with RT_LOCK:
        RUNTIME["latest_frames"][stream] = (ts, jpg_bytes)


def get_latest_frame(stream, max_age_sec=8.0):
    with RT_LOCK:
        item = RUNTIME["latest_frames"].get(stream)
    if not item:
        return None
    ts, data = item
    if (time.time() - ts) <= max_age_sec:
        return data
    return None


def ensure_dirs():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(SNAP_DIR, exist_ok=True)


def make_room_default(stream):
    if stream in DEFAULT_ROOMS:
        return copy.deepcopy(DEFAULT_ROOMS[stream])
    return {
        "label": stream,
        "preset": "general",
        "enabled": True,
        "poll_sec": 3.0,
        "motion_pct": 2.5,
        "cooldown_sec": 20,
        "questions": copy.deepcopy(GENERAL_QUESTIONS),
    }


def _normalize_room(stream, raw):
    base = make_room_default(stream)
    if isinstance(raw, dict):
        for k in ("label", "preset", "enabled", "poll_sec", "motion_pct", "cooldown_sec"):
            if k in raw:
                base[k] = raw[k]
        if isinstance(raw.get("questions"), dict) and raw["questions"]:
            base["questions"] = raw["questions"]
    base["label"] = str(base.get("label") or stream)[:40]
    base["enabled"] = bool(base.get("enabled", True))
    base["poll_sec"] = max(1.0, min(60.0, float(base.get("poll_sec", 3.0))))
    base["motion_pct"] = max(0.2, min(80.0, float(base.get("motion_pct", 2.5))))
    base["cooldown_sec"] = max(5, min(3600, int(base.get("cooldown_sec", 20))))
    if base.get("preset") not in ROOM_PRESETS:
        base["preset"] = "general"
    return base


def load_cfg():
    ensure_dirs()
    cfg = copy.deepcopy(DEFAULT_CFG)
    if os.path.isfile(CFG_PATH):
        try:
            with open(CFG_PATH, "r", encoding="utf-8") as f:
                saved = json.load(f)
            if isinstance(saved, dict):
                for k in ("enabled", "daily_limit", "resolution", "frames_per_clip", "summary_hour", "summary_use_ai"):
                    if k in saved:
                        cfg[k] = saved[k]
                if isinstance(saved.get("notifications"), dict):
                    cfg["notifications"].update(saved["notifications"])
                    if isinstance(saved["notifications"].get("channels"), dict):
                        for ch_name, ch_val in saved["notifications"]["channels"].items():
                            if isinstance(ch_val, dict):
                                cfg["notifications"]["channels"].setdefault(ch_name, {}).update(ch_val)

                # 新版分房配置
                if isinstance(saved.get("rooms"), dict):
                    rooms = {}
                    for s, rcfg in saved["rooms"].items():
                        rooms[s] = _normalize_room(s, rcfg)
                    for s in DEFAULT_ROOMS:
                        if s not in rooms:
                            rooms[s] = make_room_default(s)
                    cfg["rooms"] = rooms
                else:
                    # 自动从旧版扁平配置迁移到分房结构
                    old_streams = saved.get("streams") or list(DEFAULT_ROOMS.keys())
                    old_labels = saved.get("labels") or {}
                    old_poll = saved.get("poll_sec", 3.0)
                    old_motion = saved.get("motion_pct", 2.5)
                    old_cd = saved.get("cooldown_sec", 20)
                    for s in set(list(DEFAULT_ROOMS.keys()) + list(old_streams)):
                        rcfg = make_room_default(s)
                        if s in old_labels:
                            rcfg["label"] = old_labels[s]
                        rcfg["enabled"] = s in old_streams
                        rcfg["poll_sec"] = old_poll
                        rcfg["motion_pct"] = old_motion
                        rcfg["cooldown_sec"] = old_cd
                        cfg["rooms"][s] = _normalize_room(s, rcfg)
        except Exception:
            pass

    cfg["enabled"] = bool(cfg.get("enabled", True))
    cfg["daily_limit"] = max(10, min(50000, int(cfg.get("daily_limit", 5000))))
    if cfg.get("resolution") not in ("low", "medium", "high"):
        cfg["resolution"] = "low"
    cfg["frames_per_clip"] = max(1, min(6, int(cfg.get("frames_per_clip", 3))))
    return cfg


def save_cfg(cfg):
    ensure_dirs()
    tmp = CFG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG_PATH)


CFG = load_cfg()


def get_room_cfg(stream):
    with CFG_LOCK:
        rooms = CFG.setdefault("rooms", {})
        if stream not in rooms:
            rooms[stream] = make_room_default(stream)
        return copy.deepcopy(rooms[stream])


def get_room_label(stream, cfg=None):
    src = cfg if cfg is not None else CFG
    rooms = src.get("rooms") or {}
    if stream in rooms and rooms[stream].get("label"):
        return rooms[stream]["label"]
    if stream in DEFAULT_ROOMS:
        return DEFAULT_ROOMS[stream]["label"]
    return stream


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
        return dict(RUNTIME["cams"][stream])


def set_cam_rt(stream, **kw):
    with RT_LOCK:
        st = RUNTIME["cams"].setdefault(
            stream,
            {
                "last_diff_pct": 0.0,
                "last_poll_ts": 0.0,
                "last_frame_ok": False,
                "last_error": "",
                "analyzing": False,
            },
        )
        st.update(kw)

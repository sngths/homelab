"""go2rtc 实时取帧、轻量像素帧差侦测、ffmpeg 短片压缩与缩略图保存。"""
import io
import json
import os
import secrets
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request

from PIL import Image

from . import config


def list_go2rtc_streams():
    try:
        req = urllib.request.Request(f"{config.GO2RTC_URL}/api/streams", method="GET")
        with urllib.request.urlopen(req, timeout=4) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        if isinstance(data, dict):
            return sorted(data.keys())
    except Exception:
        pass
    return []


def fetch_frame_jpeg(stream_name, timeout=12):
    url = f"{config.GO2RTC_URL}/api/frame.jpeg?src={urllib.parse.quote(stream_name)}"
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
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-framerate",
            "1",
            "-i",
            os.path.join(td, "f%03d.jpg"),
            "-vf",
            "scale=640:360:force_original_aspect_ratio=decrease,pad=ceil(iw/2)*2:ceil(ih/2)*2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-crf",
            "24",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            out_mp4,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        if r.returncode != 0 or not os.path.isfile(out_mp4):
            raise RuntimeError(f"ffmpeg 合成失败: {r.stderr[:200]}")
        with open(out_mp4, "rb") as f:
            return f.read()


def save_thumb_jpeg(jpg_bytes, prefix="snap"):
    config.ensure_dirs()
    im = Image.open(io.BytesIO(jpg_bytes)).convert("RGB")
    im.thumbnail((640, 360))
    fname = f"{prefix}_{int(time.time())}_{secrets.token_hex(3)}.jpg"
    im.save(os.path.join(config.SNAP_DIR, fname), format="JPEG", quality=75)
    return fname

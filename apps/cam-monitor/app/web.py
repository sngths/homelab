"""HTTP API 与登录鉴权服务（兼容老款 iPad Safari 的表单 Cookie 登录）。"""
import base64
import copy
import hashlib
import hmac
import http.cookies
import http.server
import json
import os
import socketserver
import time
import urllib.parse

from . import config, db, engine, rules, video


def _session_token():
    return hmac.new(
        config.AUTH_PASS.encode("utf-8"),
        f"cam-session-v1:{config.AUTH_USER}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
}


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, content_type, body, extra_headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, obj, code=200):
        self._send(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False))

    def _send_static(self, rel_name):
        safe = os.path.basename(rel_name)
        path = os.path.join(config.STATIC_DIR, safe)
        if not os.path.isfile(path):
            self._send(404, "text/plain; charset=utf-8", "Not found")
            return
        ext = os.path.splitext(safe)[1].lower()
        ctype = STATIC_TYPES.get(ext, "application/octet-stream")
        with open(path, "rb") as f:
            data = f.read()
        self._send(200, ctype, data)

    def _is_authed(self):
        if not config.AUTH_PASS:
            return True
        expected = _session_token()
        cookie_hdr = self.headers.get("Cookie", "")
        if cookie_hdr:
            c = http.cookies.SimpleCookie()
            try:
                c.load(cookie_hdr)
                if config.SESSION_COOKIE in c and hmac.compare_digest(c[config.SESSION_COOKIE].value, expected):
                    return True
            except Exception:
                pass
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                raw = base64.b64decode(hdr[6:]).decode("utf-8", "ignore")
                u, _, p = raw.partition(":")
                if hmac.compare_digest(u, config.AUTH_USER) and hmac.compare_digest(p, config.AUTH_PASS):
                    return True
            except Exception:
                pass
        return False

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(min(length, 524288)) if length > 0 else b""

    def _read_json(self):
        raw = self._read_body()
        return json.loads(raw.decode("utf-8")) if raw else {}

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/healthz":
            self._send_json({"ok": True, "ts": int(time.time())})
            return

        if path == "/login":
            self._send_static("login.html")
            return

        if path == "/logout":
            self.send_response(302)
            self.send_header("Set-Cookie", f"{config.SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
            self.send_header("Location", "/login")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        if not self._is_authed():
            if path.startswith("/api/"):
                self._send_json({"ok": False, "error": "未登录"}, 401)
            else:
                self.send_response(302)
                self.send_header("Location", "/login")
                self.send_header("Content-Length", "0")
                self.end_headers()
            return

        if path in ("/", "/index.html"):
            self._send_static("index.html")
            return

        if path.startswith("/static/"):
            self._send_static(path[len("/static/") :])
            return

        if path == "/api/status":
            with config.CFG_LOCK:
                cfg_copy = copy.deepcopy(config.CFG)
            # 脱敏通知凭据不回传给浏览器
            ch = (cfg_copy.get("notifications") or {}).get("channels") or {}
            if isinstance(ch.get("ha"), dict) and ch["ha"].get("token"):
                ch["ha"]["token"] = "***"
            if isinstance(ch.get("wecom"), dict) and ch["wecom"].get("webhook"):
                ch["wecom"]["webhook"] = "***"
            with config.RT_LOCK:
                rt_copy = {
                    "available_streams": list(config.RUNTIME["available_streams"]),
                    "cams": copy.deepcopy(config.RUNTIME["cams"]),
                }
            self._send_json(
                {
                    "ok": True,
                    "cfg": cfg_copy,
                    "presets": {k: v["name"] for k, v in config.ROOM_PRESETS.items()},
                    "runtime": rt_copy,
                    "stats": db.db_today_stats(),
                    "days": db.db_available_days(),
                }
            )
            return

        if path == "/api/events":
            limit = int((qs.get("limit") or ["120"])[0])
            stream_f = (qs.get("stream") or [""])[0]
            day_f = (qs.get("day") or [""])[0]
            evs = db.db_list_events(limit=min(limit, 400), stream_filter=stream_f, day_filter=day_f)
            with config.CFG_LOCK:
                cfg_copy = copy.deepcopy(config.CFG)
            for ev in evs:
                ev["room_label"] = config.get_room_label(ev["stream"], cfg_copy)
                ev["semantic"] = rules.classify_event(ev) if not ev["error"] else None
            self._send_json({"ok": True, "events": evs})
            return

        if path == "/api/timeline":
            day = (qs.get("day") or [time.strftime("%Y-%m-%d")])[0]
            with config.CFG_LOCK:
                cfg_copy = copy.deepcopy(config.CFG)
            events_asc = db.db_day_events_asc(day)
            bounds = db.db_adjacent_boundary_events(day)
            tl = rules.build_timeline_and_stats(day, events_asc, cfg_copy, boundaries=bounds)
            tl["ok"] = True
            tl["days"] = db.db_available_days()
            self._send_json(tl)
            return

        if path == "/api/summary":
            day = (qs.get("day") or [time.strftime("%Y-%m-%d")])[0]
            saved = db.db_get_summary(day)
            if saved:
                self._send_json({"ok": True, "saved": True, "summary": saved})
            else:
                with config.CFG_LOCK:
                    cfg_copy = copy.deepcopy(config.CFG)
                events_asc = db.db_day_events_asc(day)
                bounds = db.db_adjacent_boundary_events(day)
                tl = rules.build_timeline_and_stats(day, events_asc, cfg_copy, boundaries=bounds)
                preview_text = rules.build_rule_summary_text(day, tl["stats"], tl["segments"])
                self._send_json(
                    {
                        "ok": True,
                        "saved": False,
                        "summary": {
                            "day": day,
                            "created_at": 0,
                            "mode": "preview",
                            "stats": tl["stats"],
                            "summary_text": preview_text,
                            "tokens_used": 0,
                        },
                    }
                )
            return

        if path == "/api/frame":
            stream = (qs.get("stream") or [""])[0]
            if not stream:
                with config.CFG_LOCK:
                    rooms = list((config.CFG.get("rooms") or {}).keys())
                stream = rooms[0] if rooms else "cam2"
            # 优先复用后台线程刚抓到的最新帧（8秒内），避免与监控线程并发争抢小米 MISS 通道
            cached = config.get_latest_frame(stream, max_age_sec=8.0)
            if cached:
                self._send(200, "image/jpeg", cached)
                return
            try:
                jpg = video.fetch_frame_jpeg(stream, timeout=12)
                config.set_latest_frame(stream, jpg, time.time())
                self._send(200, "image/jpeg", jpg)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 502)
            return

        if path.startswith("/api/snap/"):
            try:
                eid = int(path.rsplit("/", 1)[-1])
            except ValueError:
                self._send(404, "text/plain", "not found")
                return
            p = db.db_get_snap_file(eid)
            if not p:
                self._send(404, "text/plain", "snap not found")
                return
            with open(p, "rb") as f:
                self._send(200, "image/jpeg", f.read())
            return

        self._send(404, "text/plain; charset=utf-8", "Not found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path == "/login":
            raw = self._read_body().decode("utf-8", "ignore")
            form = urllib.parse.parse_qs(raw)
            u = (form.get("user") or [""])[0].strip()
            p = (form.get("pass") or [""])[0]
            if hmac.compare_digest(u, config.AUTH_USER) and hmac.compare_digest(p, config.AUTH_PASS):
                self.send_response(302)
                self.send_header(
                    "Set-Cookie",
                    f"{config.SESSION_COOKIE}={_session_token()}; Path=/; Max-Age={config.SESSION_MAX_AGE}; HttpOnly; SameSite=Lax",
                )
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(302)
                self.send_header("Location", "/login?err=1")
                self.send_header("Content-Length", "0")
                self.end_headers()
            return

        if not self._is_authed():
            self._send_json({"ok": False, "error": "未登录"}, 401)
            return

        if path == "/api/config":
            try:
                data = self._read_json()
                with config.CFG_LOCK:
                    if "enabled" in data:
                        config.CFG["enabled"] = bool(data["enabled"])
                    if "daily_limit" in data:
                        config.CFG["daily_limit"] = max(10, min(50000, int(data["daily_limit"])))
                    if "resolution" in data and data["resolution"] in ("low", "medium", "high"):
                        config.CFG["resolution"] = data["resolution"]
                    if "frames_per_clip" in data:
                        config.CFG["frames_per_clip"] = max(1, min(6, int(data["frames_per_clip"])))
                    if "summary_hour" in data:
                        sh = str(data["summary_hour"]).strip()
                        if len(sh) == 5 and sh[2] == ":":
                            config.CFG["summary_hour"] = sh
                    if "summary_use_ai" in data:
                        config.CFG["summary_use_ai"] = bool(data["summary_use_ai"])

                    # 单个房间配置更新
                    if isinstance(data.get("room_update"), dict):
                        ru = data["room_update"]
                        stream = str(ru.get("stream") or "").strip()
                        if stream:
                            rooms = config.CFG.setdefault("rooms", {})
                            cur_r = rooms.get(stream) or config.make_room_default(stream)
                            if "label" in ru:
                                cur_r["label"] = str(ru["label"]).strip()[:40] or stream
                            if "enabled" in ru:
                                cur_r["enabled"] = bool(ru["enabled"])
                            if "poll_sec" in ru:
                                cur_r["poll_sec"] = max(1.0, min(60.0, float(ru["poll_sec"])))
                            if "motion_pct" in ru:
                                cur_r["motion_pct"] = max(0.2, min(80.0, float(ru["motion_pct"])))
                            if "cooldown_sec" in ru:
                                cur_r["cooldown_sec"] = max(5, min(3600, int(ru["cooldown_sec"])))
                            if "apply_preset" in ru and ru["apply_preset"] in config.ROOM_PRESETS:
                                preset_key = ru["apply_preset"]
                                cur_r["preset"] = preset_key
                                cur_r["questions"] = copy.deepcopy(config.ROOM_PRESETS[preset_key]["questions"])
                            elif "questions" in ru:
                                if not isinstance(ru["questions"], dict) or not ru["questions"]:
                                    raise ValueError("questions 必须是非空 JSON 对象")
                                cur_r["questions"] = ru["questions"]
                            rooms[stream] = cur_r

                    config.save_cfg(config.CFG)
                    cfg_copy = copy.deepcopy(config.CFG)
                self._send_json({"ok": True, "cfg": cfg_copy})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/analyze":
            try:
                data = self._read_json()
                stream = str(data.get("stream") or "").strip()
                if not stream:
                    with config.CFG_LOCK:
                        rooms = list((config.CFG.get("rooms") or {}).keys())
                    stream = rooms[0] if rooms else "cam2"
                jpg = video.fetch_frame_jpeg(stream, timeout=12)
                res = engine.run_analysis(stream, jpg, "manual", 0.0)
                self._send_json(res, 200 if res.get("ok") else 500)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
            return

        if path == "/api/summary/generate":
            try:
                data = self._read_json()
                day = str(data.get("day") or time.strftime("%Y-%m-%d")).strip()
                use_ai = data.get("use_ai") if "use_ai" in data else None
                res = engine.generate_daily_summary(day=day, use_ai=use_ai)
                self._send_json({"ok": True, "summary": res})
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
            return

        if path == "/api/events/clear":
            db.db_clear_events()
            self._send_json({"ok": True})
            return

        self._send(404, "text/plain; charset=utf-8", "Not found")


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def run_server():
    srv = ThreadedServer(("0.0.0.0", config.PORT), Handler)
    print(f"cam-monitor listening on 0.0.0.0:{config.PORT} (go2rtc={config.GO2RTC_URL})", flush=True)
    srv.serve_forever()

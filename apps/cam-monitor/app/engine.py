"""核心监控调度引擎：分房后台线程、AI 抓拍分析、定时每日看护总结。"""
import copy
import threading
import time

from . import ai_client, config, db, notifier, rules, video

WORKERS = {}  # stream -> Thread


def run_analysis(stream_name, first_frame_jpg, trigger_type, diff_pct):
    with config.API_SEM:
        config.set_cam_rt(stream_name, analyzing=True)
        try:
            with config.CFG_LOCK:
                cfg_snap = copy.deepcopy(config.CFG)
            room_cfg = (cfg_snap.get("rooms") or {}).get(stream_name) or config.make_room_default(stream_name)

            n_frames = max(1, min(6, int(cfg_snap.get("frames_per_clip", 3))))
            resolution = cfg_snap.get("resolution", "low")
            if resolution not in ("low", "medium", "high"):
                resolution = "low"
            questions = room_cfg.get("questions") or config.GENERAL_QUESTIONS
            daily_limit = int(cfg_snap.get("daily_limit", 5000))

            stats = db.db_today_stats()
            if trigger_type != "manual" and stats["calls"] >= daily_limit:
                msg = f"已达今日调用上限 ({daily_limit} 次)，暂停自动调用"
                config.set_cam_rt(stream_name, last_error=msg)
                return {"ok": False, "error": msg}

            frames = [first_frame_jpg]
            for _ in range(n_frames - 1):
                time.sleep(0.9)
                try:
                    frames.append(video.fetch_frame_jpeg(stream_name, timeout=10))
                except Exception:
                    break

            mid_jpg = frames[len(frames) // 2]
            snap_file = video.save_thumb_jpeg(mid_jpg, prefix=stream_name)

            if len(frames) >= 2:
                mp4 = video.frames_to_mp4(frames)
                answers, latency_ms, total_tokens, img_tokens = ai_client.call_gemini_decision(
                    mp4, "video/mp4", "video", questions, resolution=resolution
                )
            else:
                answers, latency_ms, total_tokens, img_tokens = ai_client.call_gemini_decision(
                    mid_jpg, "image/jpeg", "image", questions, resolution=resolution
                )

            eid = db.db_insert_event(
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

            # 评估告警并记录（推送默认关闭，等待后续与用户对齐通道）
            alert_obj = rules.check_alert_candidate(stream_name, eid, answers, cfg_snap)
            if alert_obj:
                notified = notifier.dispatch_alert(cfg_snap, alert_obj)
                db.db_insert_alert(
                    stream=alert_obj["stream"],
                    level=alert_obj["level"],
                    kind=alert_obj["kind"],
                    title=alert_obj["title"],
                    detail=alert_obj["detail"],
                    event_id=eid,
                    notified=notified,
                )

            # 更新该房间的语义状态（供主卧静止入睡确认心跳判断使用）
            now_done = time.time()
            sem = rules.classify_event({"answers": answers})
            rt_upd = {
                "last_error": "",
                "last_state": sem["state"],
                "last_event_ts": now_done,
            }
            if sem["toddler"] >= 0.50 or sem["state"] == "sleeping":
                rt_upd["last_toddler_ts"] = now_done
            config.set_cam_rt(stream_name, **rt_upd)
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
            config.set_cam_rt(stream_name, last_error=err)
            db.db_insert_event(stream_name, trigger_type, diff_pct, 0, 0, 0, {}, snap_file="", error=err)
            return {"ok": False, "error": err}
        finally:
            config.set_cam_rt(stream_name, analyzing=False)


def generate_daily_summary(day=None, use_ai=None):
    day = day or time.strftime("%Y-%m-%d")
    with config.CFG_LOCK:
        cfg_snap = copy.deepcopy(config.CFG)
    events = db.db_day_events_asc(day)
    bounds = db.db_adjacent_boundary_events(day)
    tl = rules.build_timeline_and_stats(day, events, cfg_snap, boundaries=bounds)
    stats = tl["stats"]
    segments = tl["segments"]

    want_ai = bool(cfg_snap.get("summary_use_ai", True)) if use_ai is None else bool(use_ai)
    tokens_used = 0
    mode = "rule"
    summary_text = ""

    if want_ai and stats["total_events"] > 0 and config.GEMINI_API_KEY:
        compact = [
            {
                "room": s["room_label"],
                "time": f"{s['start_hm']}-{s['end_hm']}",
                "dur_min": s["duration_min"],
                "state": "短暂离框" if s.get("brief_alone") else s["state_label"],
                "activity": s["main_activity"],
                "ongoing": bool(s.get("ongoing")),
                "count": s["event_count"],
                "max_safety": s["max_safety"],
                "max_bed_edge": s["max_bed_edge"],
                "max_alone": s["max_alone"],
            }
            for s in reversed(segments)
        ]
        try:
            summary_text, tokens_used, model = ai_client.call_gemini_text_summary(day, stats, compact)
            mode = f"ai:{model}"
        except Exception:
            summary_text = ""

    if not summary_text:
        summary_text = rules.build_rule_summary_text(day, stats, segments)
        mode = "rule"

    return db.db_save_summary(day, mode, stats, summary_text, tokens_used)


def _toddler_seen_newer_elsewhere(my_stream, my_toddler_ts):
    with config.RT_LOCK:
        for s, st in config.RUNTIME["cams"].items():
            if s != my_stream and float(st.get("last_toddler_ts") or 0.0) > my_toddler_ts:
                return True
    return False


def camera_worker(stream):
    prev_gray = None
    last_trigger_ts = 0.0
    fail_streak = 0
    idle_checked_for_ts = 0.0
    while True:
        with config.CFG_LOCK:
            global_enabled = bool(config.CFG.get("enabled", True))
            room_cfg = (config.CFG.get("rooms") or {}).get(stream)
            if room_cfg is None:
                room_cfg = config.make_room_default(stream)
                config.CFG.setdefault("rooms", {})[stream] = room_cfg
            room_enabled = bool(room_cfg.get("enabled", True))
            room_preset = room_cfg.get("preset", "general")
            poll_sec = max(1.0, min(60.0, float(room_cfg.get("poll_sec", 3.0))))
            motion_pct = max(0.2, min(80.0, float(room_cfg.get("motion_pct", 2.5))))
            cooldown_sec = max(5, min(3600, int(room_cfg.get("cooldown_sec", 20))))

        with config.RT_LOCK:
            avail = list(config.RUNTIME["available_streams"])

        if (not global_enabled) or (not room_enabled) or (stream not in avail):
            config.set_cam_rt(stream, last_frame_ok=False)
            prev_gray = None
            fail_streak = 0
            time.sleep(3.0)
            continue

        try:
            jpg = video.fetch_frame_jpeg(stream, timeout=12)
            gray = video.jpeg_to_gray_small(jpg)
            diff_pct = video.calc_diff_pct(prev_gray, gray) if prev_gray is not None else 0.0
            prev_gray = gray
            now = time.time()
            fail_streak = 0
            config.set_latest_frame(stream, jpg, now)
            # 取帧成功后立即清除旧的取帧报错，避免偶发断流重连后红灯常驻
            cur_rt = config.get_cam_rt(stream)
            upd = {"last_diff_pct": round(diff_pct, 2), "last_poll_ts": now, "last_frame_ok": True}
            if str(cur_rt.get("last_error", "")).startswith("取帧失败"):
                upd["last_error"] = ""
            config.set_cam_rt(stream, **upd)

            if diff_pct >= motion_pct and (now - last_trigger_ts >= cooldown_sec):
                last_trigger_ts = now
                run_analysis(stream, jpg, "motion", diff_pct)
            elif room_preset == "bedroom":
                # 主卧静止入睡确认心跳：记录到宝宝在场后，连续 6 分钟无移动且未标记为睡眠、且客厅未见宝宝时，补拍 1 次确认入睡
                last_ev_ts = float(cur_rt.get("last_event_ts") or 0.0)
                last_tod_ts = float(cur_rt.get("last_toddler_ts") or 0.0)
                last_state = cur_rt.get("last_state") or ""
                if (
                    last_ev_ts > 0
                    and last_tod_ts > 0
                    and last_state != "sleeping"
                    and idle_checked_for_ts != last_ev_ts
                    and 360 <= (now - last_ev_ts) <= 1800
                    and (now - last_tod_ts) <= 1800
                    and not _toddler_seen_newer_elsewhere(stream, last_tod_ts)
                ):
                    idle_checked_for_ts = last_ev_ts
                    last_trigger_ts = now
                    run_analysis(stream, jpg, "idle_sleep_check", 0.0)
        except Exception as e:
            fail_streak += 1
            # 连续失败 2 次才在界面显红报错，过滤小米 MISS 偶发单次重连抖动
            if fail_streak >= 2:
                config.set_cam_rt(stream, last_frame_ok=False, last_error=f"取帧失败: {e}")
            time.sleep(4.0)
            continue

        time.sleep(poll_sec)


def supervisor_loop():
    while True:
        avail = video.list_go2rtc_streams()
        with config.RT_LOCK:
            config.RUNTIME["available_streams"] = avail
        for s in avail:
            config.get_cam_rt(s)
            with config.CFG_LOCK:
                if s not in config.CFG.setdefault("rooms", {}):
                    config.CFG["rooms"][s] = config.make_room_default(s)
            if s not in WORKERS or not WORKERS[s].is_alive():
                t = threading.Thread(target=camera_worker, args=(s,), daemon=True)
                WORKERS[s] = t
                t.start()
        time.sleep(5.0)


def summary_scheduler_loop():
    """每天到达配置时间（默认 20:30）时自动生成一次今日看护日报。"""
    last_auto_day = ""
    while True:
        try:
            with config.CFG_LOCK:
                target_hm = str(config.CFG.get("summary_hour", "20:30"))
            today = time.strftime("%Y-%m-%d")
            now_hm = time.strftime("%H:%M")
            if today != last_auto_day and now_hm >= target_hm:
                existing = db.db_get_summary(today)
                stats = db.db_today_stats(today)
                if stats["calls"] > 0 and (not existing or existing.get("created_at", 0) < int(time.time()) - 3600):
                    generate_daily_summary(today)
                last_auto_day = today
        except Exception:
            pass
        time.sleep(60.0)

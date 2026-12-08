"""分房语义解析、告警判定、24小时时间线聚合与确定性统计总结。"""
import time

from . import config

ACTIVITY_LABELS = {
    # 客厅 & 旧版通用
    "empty": "无人",
    "adult_with_child": "大人陪娃",
    "eating_feeding": "吃饭/喂饭",
    "toddler_playing_alone": "宝宝独自玩耍",
    "adult_chores": "大人做家务",
    "resting": "休息/看电视",
    # 主卧专属
    "toddler_sleeping": "宝宝安静睡觉",
    "toddler_awake_moving": "宝宝醒来活动",
    "toddler_near_edge": "宝宝靠近床沿/下床",
    "adult_soothing": "大人哄睡/陪护",
    "adult_tidying": "大人整理/休息",
}

STATE_META = {
    "alert": {"label": "安全/床沿告警", "color": "#ef4444"},
    "alone": {"label": "宝宝独自", "color": "#f59e0b"},
    "sleeping": {"label": "宝宝睡觉", "color": "#38bdf8"},
    "accompanied": {"label": "大人陪护", "color": "#22c55e"},
    "toddler_awake": {"label": "宝宝活动", "color": "#2dd4bf"},
    "adult_only": {"label": "大人在场", "color": "#818cf8"},
    "empty": {"label": "无人", "color": "#475569"},
}


def noul_score(answers, key):
    item = (answers or {}).get(key)
    if not isinstance(item, dict):
        return 0.0
    for field in ("noul", "probability", "score"):
        if field in item and isinstance(item[field], (int, float)):
            return float(item[field])
    return 0.0


def top_activity(answers):
    """兼容旧版 scene_activity 以及新版分房 living_activity / bedroom_activity。"""
    for k in ("living_activity", "bedroom_activity", "scene_activity"):
        item = (answers or {}).get(k)
        if not isinstance(item, dict):
            continue
        ch = item.get("choice")
        # Gemini Decision 1 实际返回: {"choice": "adult_chores", "confidence": 0.59, "probabilities": {...}}
        if isinstance(ch, str) and ch:
            probs = item.get("probabilities")
            if isinstance(probs, dict) and isinstance(probs.get(ch), (int, float)):
                return ch, float(probs[ch])
            if isinstance(item.get("confidence"), (int, float)):
                return ch, float(item["confidence"])
            return ch, 1.0
        # 兼容 dict 形式
        probs = ch if isinstance(ch, dict) else item.get("probabilities")
        if isinstance(probs, dict):
            best_k = ""
            best_v = -1.0
            for ck, cv in probs.items():
                try:
                    fv = float(cv)
                except Exception:
                    continue
                if fv > best_v:
                    best_v = fv
                    best_k = ck
            if best_k:
                return best_k, best_v
    return "", 0.0


def door_open_score(answers):
    return max(noul_score(answers, "door_or_fridge_open"), noul_score(answers, "fridge_or_door_open"))


def classify_event(ev):
    ans = ev.get("answers") or {}
    safety = noul_score(ans, "safety_alert")
    bed_edge = noul_score(ans, "bed_edge_risk")
    alone = noul_score(ans, "toddler_alone")
    toddler = noul_score(ans, "toddler_present")
    adult = noul_score(ans, "adult_present")
    door_open = door_open_score(ans)
    act_key, act_prob = top_activity(ans)

    adult_here = adult >= 0.50
    adult_absent = adult < 0.45
    toddler_here = toddler >= 0.50

    # 联合判定：大人明确在场时过滤掉床沿/擦边安全误报，并杜绝“大人90%却判宝宝独自”的自相矛盾
    is_bed_alert = (bed_edge >= 0.60 and not adult_here) or (bed_edge >= 0.82)
    is_safety_alert = (safety >= 0.65 and not adult_here) or (safety >= 0.78)
    is_true_alone = toddler_here and adult_absent and (
        alone >= 0.55 or (act_key in ("toddler_playing_alone", "toddler_near_edge") and act_prob >= 0.50)
    )

    act_label = ACTIVITY_LABELS.get(act_key, act_key or "")

    if is_safety_alert or is_bed_alert:
        state = "alert"
    elif act_key == "toddler_sleeping" and act_prob >= 0.45:
        # 宝宝在主卧安静睡觉时，即使没有大人同框也归为“宝宝睡觉”
        state = "sleeping"
    elif is_true_alone:
        state = "alone"
    elif (toddler_here and adult_here) or (
        act_key in ("adult_with_child", "eating_feeding", "adult_soothing") and act_prob >= 0.45
    ):
        state = "accompanied"
        if act_key in ("empty", "toddler_playing_alone", "toddler_near_edge", ""):
            act_label = "大人同在房间"
    elif act_key == "toddler_awake_moving" or toddler >= 0.55:
        state = "toddler_awake"
        if act_key == "empty" or not act_label:
            act_label = "宝宝活动"
    elif adult >= 0.55 or (act_key in ("adult_chores", "resting", "adult_tidying") and act_prob >= 0.45):
        state = "adult_only"
        if act_key == "empty" or not act_label:
            act_label = "大人在场"
    else:
        state = "empty"
        act_label = "无人"

    return {
        "state": state,
        "state_label": STATE_META[state]["label"],
        "color": STATE_META[state]["color"],
        "activity_key": act_key,
        "activity_label": act_label or STATE_META[state]["label"],
        "activity_prob": round(act_prob, 3),
        "safety": round(safety, 3),
        "bed_edge": round(bed_edge, 3),
        "alone": round(alone, 3) if is_true_alone else 0.0,
        "raw_alone": round(alone, 3),
        "adult": round(adult, 3),
        "toddler": round(toddler, 3),
        "door_open": round(door_open, 3),
        "is_safety_alert": is_safety_alert,
        "is_bed_alert": is_bed_alert,
        "is_true_alone": is_true_alone,
    }


def _fmt_hm(ts):
    return time.strftime("%H:%M", time.localtime(int(ts)))


def _minute_of_day(ts):
    lt = time.localtime(int(ts))
    return lt.tm_hour * 60 + lt.tm_min + lt.tm_sec / 60.0


def build_timeline_and_stats(day, events_asc, cfg):
    """将一天的事件按房间合并为连续时间段，并生成 24h 时间轴与统计 KPI。"""
    by_room = {}
    rooms_cfg = cfg.get("rooms") or {}
    for s in rooms_cfg:
        by_room[s] = []
    for ev in events_asc:
        by_room.setdefault(ev["stream"], []).append(ev)

    all_segments = []
    bars = []

    feeding_count = 0
    door_open_count = 0
    alert_count = 0
    first_active_ts = None
    last_active_ts = None

    for ev in events_asc:
        info = classify_event(ev)
        if info["state"] != "empty":
            if first_active_ts is None:
                first_active_ts = ev["ts"]
            last_active_ts = ev["ts"]
        if info["activity_key"] == "eating_feeding" and info["activity_prob"] >= 0.45:
            feeding_count += 1
        if info["door_open"] >= 0.55:
            door_open_count += 1
        if info["state"] == "alert":
            alert_count += 1

    for stream, evs in by_room.items():
        room_label = config.get_room_label(stream, cfg)
        room_segs = []
        cur = None
        for ev in evs:
            info = classify_event(ev)
            state = info["state"]
            ts = int(ev["ts"])
            # 睡眠在静止画面下不会频繁触发移动，允许更长的静默合并间隔（90分钟）；其他状态 10 分钟内合并
            max_gap = 5400 if state == "sleeping" else 600

            can_merge = (
                cur is not None
                and cur["state"] == state
                and (ts - cur["end_ts"]) <= max_gap
            )
            if can_merge:
                cur["end_ts"] = ts
                cur["event_count"] += 1
                cur["event_ids"].append(ev["id"])
                cur["max_safety"] = max(cur["max_safety"], info["safety"] if info["is_safety_alert"] else 0.0)
                cur["max_bed_edge"] = max(cur["max_bed_edge"], info["bed_edge"] if info["is_bed_alert"] else 0.0)
                cur["max_alone"] = max(cur["max_alone"], info["alone"])
                cur["activities"][info["activity_label"]] = cur["activities"].get(info["activity_label"], 0) + 1
                if ev.get("has_snap") and (info["safety"] >= cur["sample_risk"] or not cur["sample_event_id"]):
                    cur["sample_event_id"] = ev["id"]
                    cur["sample_risk"] = max(info["safety"], info["bed_edge"], info["alone"])
            else:
                if cur is not None:
                    room_segs.append(cur)
                cur = {
                    "stream": stream,
                    "room_label": room_label,
                    "state": state,
                    "state_label": info["state_label"],
                    "color": info["color"],
                    "start_ts": ts,
                    "end_ts": ts,
                    "event_count": 1,
                    "event_ids": [ev["id"]],
                    "max_safety": info["safety"] if info["is_safety_alert"] else 0.0,
                    "max_bed_edge": info["bed_edge"] if info["is_bed_alert"] else 0.0,
                    "max_alone": info["alone"],
                    "activities": {info["activity_label"]: 1},
                    "sample_event_id": ev["id"] if ev.get("has_snap") else 0,
                    "sample_risk": max(info["safety"], info["bed_edge"], info["alone"]),
                }
        if cur is not None:
            room_segs.append(cur)

        # 补充每个时间段的可视跨度与主活动文案
        bar_items = []
        now_ts = int(time.time())
        is_today = (day == time.strftime("%Y-%m-%d", time.localtime(now_ts)))

        for idx, seg in enumerate(room_segs):
            seg["ongoing"] = False
            raw_dur_sec = seg["end_ts"] - seg["start_ts"]
            # 对于睡眠段：
            # 1) 如果下一段是同房间非睡眠状态且在 2.5 小时内，认为一直睡到下一段开始
            # 2) 如果是今日该房间的最后一段且在 3 小时内，认为宝宝当前正在睡觉中，实时累加到现在
            if seg["state"] == "sleeping":
                if idx + 1 < len(room_segs):
                    next_start = room_segs[idx + 1]["start_ts"]
                    if 0 < (next_start - seg["end_ts"]) <= 9000:
                        seg["end_ts"] = next_start
                        raw_dur_sec = seg["end_ts"] - seg["start_ts"]
                elif is_today and 0 < (now_ts - seg["end_ts"]) <= 10800:
                    seg["end_ts"] = now_ts
                    raw_dur_sec = seg["end_ts"] - seg["start_ts"]
                    seg["ongoing"] = True

            raw_dur_min = raw_dur_sec / 60.0
            dur_min = max(1, int(round(raw_dur_min))) if raw_dur_min >= 0.5 else 1
            seg["duration_min"] = dur_min
            seg["start_hm"] = _fmt_hm(seg["start_ts"])
            seg["end_hm"] = "进行中" if seg["ongoing"] else _fmt_hm(seg["end_ts"])
            seg["brief_alone"] = bool(seg["state"] == "alone" and seg["event_count"] == 1 and raw_dur_sec < 45)
            top_act = sorted(seg["activities"].items(), key=lambda kv: kv[1], reverse=True)[0][0]
            seg["main_activity"] = top_act
            del seg["activities"]
            del seg["sample_risk"]

            start_m = _minute_of_day(seg["start_ts"])
            end_m = max(start_m + 4.0, _minute_of_day(seg["end_ts"]))
            if end_m > 1440.0:
                end_m = 1440.0
            bar_items.append(
                {
                    "room_label": room_label,
                    "state": seg["state"],
                    "state_label": "短暂独自/离框" if seg["brief_alone"] else seg["state_label"],
                    "main_activity": seg["main_activity"],
                    "color": seg["color"],
                    "start_min": round(start_m, 1),
                    "end_min": round(end_m, 1),
                    "start_hm": seg["start_hm"],
                    "end_hm": seg["end_hm"],
                    "duration_min": seg["duration_min"],
                    "event_count": seg["event_count"],
                    "ongoing": seg["ongoing"],
                }
            )
            all_segments.append(seg)

        bars.append(
            {
                "stream": stream,
                "room_label": room_label,
                "event_count": len(evs),
                "segments": bar_items,
            }
        )

    # 汇总当日 KPI（区分持续独自 vs 单次短暂离框）
    sleep_segs = [s for s in all_segments if s["state"] == "sleeping"]
    sleep_minutes = sum(s["duration_min"] for s in sleep_segs)
    sleeping_now = any(s.get("ongoing") for s in sleep_segs)
    accompanied_minutes = sum(s["duration_min"] for s in all_segments if s["state"] == "accompanied")
    sustained_alone = [s for s in all_segments if s["state"] == "alone" and not s.get("brief_alone")]
    brief_alone = [s for s in all_segments if s["state"] == "alone" and s.get("brief_alone")]
    alone_count = len(sustained_alone)
    alone_minutes = sum(s["duration_min"] for s in sustained_alone)
    max_alone_minutes = max([s["duration_min"] for s in sustained_alone] or [0])
    brief_alone_count = len(brief_alone)

    # 按时间倒序展示合并时间段（最新在上，更适合日常翻看）
    all_segments.sort(key=lambda s: s["end_ts"], reverse=True)

    stats = {
        "day": day,
        "total_events": len(events_asc),
        "sleep_minutes": sleep_minutes,
        "sleeping_now": sleeping_now,
        "accompanied_minutes": accompanied_minutes,
        "alone_count": alone_count,
        "alone_minutes": alone_minutes,
        "max_alone_minutes": max_alone_minutes,
        "brief_alone_count": brief_alone_count,
        "feeding_count": feeding_count,
        "alert_count": alert_count,
        "door_open_count": door_open_count,
        "first_activity": _fmt_hm(first_active_ts) if first_active_ts else "--",
        "last_activity": _fmt_hm(last_active_ts) if last_active_ts else "--",
    }

    return {
        "day": day,
        "stats": stats,
        "bars": bars,
        "segments": all_segments,
        "legend": [
            {"state": k, "label": v["label"], "color": v["color"]}
            for k, v in STATE_META.items()
        ],
    }


def build_rule_summary_text(day, stats, segments):
    """纯规则生成的确定性中文看护日报（0 额外 Token，也作为 AI 失败时的兜底）。"""
    if not stats.get("total_events"):
        return f"{day} 暂无有效监控识别记录。"

    sleep_txt = f"{stats['sleep_minutes']} 分钟（当前正在睡眠中）" if stats.get("sleeping_now") else f"{stats['sleep_minutes']} 分钟"
    lines = [
        f"📅 {day} 家庭看护统计（共识别 {stats['total_events']} 次动态，活跃时段 {stats['first_activity']} – {stats['last_activity']}）：",
        f"• 陪护与睡眠：大人陪护累计约 {stats['accompanied_minutes']} 分钟，主卧估算睡眠约 {sleep_txt}，记录吃饭/喂饭 {stats['feeding_count']} 次。",
    ]
    if stats["alone_count"] > 0:
        extra = f"（另记录到 {stats.get('brief_alone_count', 0)} 次单帧短暂离框）" if stats.get("brief_alone_count") else ""
        lines.append(
            f"• 宝宝独自情况：检测到 {stats['alone_count']} 段持续独自在场，累计约 {stats['alone_minutes']} 分钟（最长单段约 {stats['max_alone_minutes']} 分钟）{extra}。"
        )
    elif stats.get("brief_alone_count", 0) > 0:
        lines.append(f"• 宝宝独自情况：无持续独自时段，仅检测到 {stats['brief_alone_count']} 次短暂单帧离框（<1 分钟）。")
    else:
        lines.append("• 宝宝独自情况：今日未检测到宝宝独自无人看护时段。")

    if stats["alert_count"] > 0:
        alert_segs = [s for s in segments if s["state"] == "alert"][:3]
        brief = "、".join(f"{s['start_hm']}({s['room_label']})" for s in alert_segs)
        lines.append(f"• 安全/床沿告警：共触发 {stats['alert_count']} 次（例如 {brief}），建议在下方时间线点击核对快照。")
    else:
        lines.append("• 安全/床沿告警：全天无高危安全或床沿跌落告警。")

    if stats["door_open_count"] > 0:
        lines.append(f"• 门/冰箱提醒：记录到冰箱门或房门敞开 {stats['door_open_count']} 次。")

    return "\n".join(lines)


def check_alert_candidate(stream, event_id, answers, cfg):
    """检测当前事件是否触发安全告警或床沿风险（与 classify_event 保持一致，过滤大人陪同误报）。"""
    room_label = config.get_room_label(stream, cfg)
    safety = noul_score(answers, "safety_alert")
    bed_edge = noul_score(answers, "bed_edge_risk")
    adult_here = noul_score(answers, "adult_present") >= 0.50

    if (safety >= 0.65 and not adult_here) or safety >= 0.78:
        return {
            "stream": stream,
            "level": "critical",
            "kind": "safety_alert",
            "title": f"⚠️ {room_label} 安全风险告警",
            "detail": f"{room_label} 检测到潜在安全风险（置信度 {int(safety * 100)}%），请打开看护面板核实。",
            "event_id": event_id,
        }
    if (bed_edge >= 0.60 and not adult_here) or bed_edge >= 0.82:
        return {
            "stream": stream,
            "level": "critical",
            "kind": "bed_edge_risk",
            "title": f"⚠️ {room_label} 床沿跌落风险",
            "detail": f"{room_label} 检测到宝宝独自靠近床沿或试图下床（置信度 {int(bed_edge * 100)}%），请注意看护。",
            "event_id": event_id,
        }
    return None

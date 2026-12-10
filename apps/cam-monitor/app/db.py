"""SQLite 数据持久化（100% 兼容原有 events 表，新增每日总结与告警记录表）。"""
import json
import os
import sqlite3
import threading
import time

from . import config

DB_LOCK = threading.Lock()


def _connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=15)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    config.ensure_dirs()
    with DB_LOCK:
        conn = _connect()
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
        conn.execute("CREATE INDEX IF NOT EXISTS idx_events_day_stream ON events(day, stream)")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_summaries (
                day TEXT PRIMARY KEY,
                created_at INTEGER NOT NULL,
                mode TEXT NOT NULL,
                stats_json TEXT NOT NULL,
                summary_text TEXT NOT NULL,
                tokens_used INTEGER DEFAULT 0
            )
            """
        )

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                day TEXT NOT NULL,
                stream TEXT NOT NULL,
                level TEXT NOT NULL,
                kind TEXT NOT NULL,
                title TEXT NOT NULL,
                detail TEXT DEFAULT '',
                event_id INTEGER DEFAULT 0,
                notified INTEGER DEFAULT 0
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_alerts_day ON alert_events(day)")
        conn.commit()
        conn.close()


def db_today_stats(day=None):
    day = day or time.strftime("%Y-%m-%d")
    with DB_LOCK:
        conn = _connect()
        row = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(total_tokens),0), COALESCE(AVG(latency_ms),0) "
            "FROM events WHERE day=? AND error=''",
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


def db_available_days(limit=30):
    today = time.strftime("%Y-%m-%d")
    with DB_LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT DISTINCT day FROM events ORDER BY day DESC LIMIT ?",
            (int(limit),),
        ).fetchall()
        conn.close()
    days = [r[0] for r in rows if r[0]]
    if today not in days:
        days.insert(0, today)
    return days


def db_insert_event(
    stream,
    trigger_type,
    diff_pct,
    latency_ms,
    total_tokens,
    image_tokens,
    answers,
    snap_file="",
    error="",
):
    ts = int(time.time())
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    with DB_LOCK:
        conn = _connect()
        cur = conn.execute(
            """
            INSERT INTO events(
                ts, day, stream, trigger_type, diff_pct, latency_ms,
                total_tokens, image_tokens, answers_json, snap_file, error
            )
            VALUES(?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                ts,
                day,
                stream,
                trigger_type,
                round(float(diff_pct), 2),
                int(latency_ms),
                int(total_tokens),
                int(image_tokens),
                json.dumps(answers, ensure_ascii=False),
                snap_file,
                error,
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
            [os.path.join(config.SNAP_DIR, fn) for fn in os.listdir(config.SNAP_DIR) if fn.endswith(".jpg")],
            key=lambda p: os.path.getmtime(p),
            reverse=True,
        )
        for old in files[config.MAX_SNAPS :]:
            try:
                os.remove(old)
            except OSError:
                pass
    except OSError:
        pass


def _row_to_event(r):
    try:
        ans = json.loads(r[9] or "{}")
    except Exception:
        ans = {}
    return {
        "id": r[0],
        "ts": r[1],
        "day": r[2],
        "stream": r[3],
        "trigger_type": r[4],
        "diff_pct": r[5],
        "latency_ms": r[6],
        "total_tokens": r[7],
        "image_tokens": r[8],
        "answers": ans,
        "has_snap": bool(r[10] and os.path.isfile(os.path.join(config.SNAP_DIR, r[10]))),
        "error": r[11] or "",
    }


def db_list_events(limit=120, stream_filter="", day_filter=""):
    clauses = []
    params = []
    if stream_filter:
        clauses.append("stream=?")
        params.append(stream_filter)
    if day_filter:
        clauses.append("day=?")
        params.append(day_filter)
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = (
        "SELECT id, ts, day, stream, trigger_type, diff_pct, latency_ms, total_tokens, "
        f"image_tokens, answers_json, snap_file, error FROM events {where} ORDER BY id DESC LIMIT ?"
    )
    params.append(int(limit))
    with DB_LOCK:
        conn = _connect()
        rows = conn.execute(sql, tuple(params)).fetchall()
        conn.close()
    return [_row_to_event(r) for r in rows]


def db_day_events_asc(day):
    with DB_LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT id, ts, day, stream, trigger_type, diff_pct, latency_ms, total_tokens, "
            "image_tokens, answers_json, snap_file, error "
            "FROM events WHERE day=? AND error='' ORDER BY ts ASC, id ASC",
            (day,),
        ).fetchall()
        conn.close()
    return [_row_to_event(r) for r in rows]


def db_adjacent_boundary_events(day):
    """获取跨午夜衔接所需的边界事件：前一天最后一条（21:00后）与次日第一条（03:00前），按 stream 分组。"""
    try:
        day_start = int(time.mktime(time.strptime(day + " 00:00:00", "%Y-%m-%d %H:%M:%S")))
    except Exception:
        return {"prev": {}, "next": {}}
    day_end = day_start + 86400
    prev_min = day_start - 3 * 3600
    next_max = day_end + 3 * 3600

    with DB_LOCK:
        conn = _connect()
        prev_rows = conn.execute(
            "SELECT id, ts, day, stream, trigger_type, diff_pct, latency_ms, total_tokens, "
            "image_tokens, answers_json, snap_file, error "
            "FROM events WHERE ts>=? AND ts<? AND error='' ORDER BY ts DESC, id DESC",
            (prev_min, day_start),
        ).fetchall()
        next_rows = conn.execute(
            "SELECT id, ts, day, stream, trigger_type, diff_pct, latency_ms, total_tokens, "
            "image_tokens, answers_json, snap_file, error "
            "FROM events WHERE ts>=? AND ts<? AND error='' ORDER BY ts ASC, id ASC",
            (day_end, next_max),
        ).fetchall()
        conn.close()

    prev_map = {}
    for r in prev_rows:
        ev = _row_to_event(r)
        if ev["stream"] not in prev_map:
            prev_map[ev["stream"]] = ev
    next_map = {}
    for r in next_rows:
        ev = _row_to_event(r)
        if ev["stream"] not in next_map:
            next_map[ev["stream"]] = ev
    return {"prev": prev_map, "next": next_map, "day_start": day_start, "day_end": day_end}


def db_get_snap_file(eid):
    with DB_LOCK:
        conn = _connect()
        row = conn.execute("SELECT snap_file FROM events WHERE id=?", (int(eid),)).fetchone()
        conn.close()
    if not row or not row[0]:
        return None
    p = os.path.join(config.SNAP_DIR, os.path.basename(row[0]))
    return p if os.path.isfile(p) else None


def db_clear_events():
    with DB_LOCK:
        conn = _connect()
        conn.execute("DELETE FROM events")
        conn.execute("DELETE FROM alert_events")
        conn.execute("DELETE FROM daily_summaries")
        conn.commit()
        conn.close()
    try:
        for fn in os.listdir(config.SNAP_DIR):
            if fn.endswith(".jpg"):
                try:
                    os.remove(os.path.join(config.SNAP_DIR, fn))
                except OSError:
                    pass
    except OSError:
        pass


def db_get_summary(day):
    with DB_LOCK:
        conn = _connect()
        row = conn.execute(
            "SELECT day, created_at, mode, stats_json, summary_text, tokens_used "
            "FROM daily_summaries WHERE day=?",
            (day,),
        ).fetchone()
        conn.close()
    if not row:
        return None
    try:
        stats = json.loads(row[3] or "{}")
    except Exception:
        stats = {}
    return {
        "day": row[0],
        "created_at": row[1],
        "mode": row[2],
        "stats": stats,
        "summary_text": row[4],
        "tokens_used": int(row[5] or 0),
    }


def db_save_summary(day, mode, stats, summary_text, tokens_used=0):
    now = int(time.time())
    with DB_LOCK:
        conn = _connect()
        conn.execute(
            """
            INSERT INTO daily_summaries(day, created_at, mode, stats_json, summary_text, tokens_used)
            VALUES(?,?,?,?,?,?)
            ON CONFLICT(day) DO UPDATE SET
                created_at=excluded.created_at,
                mode=excluded.mode,
                stats_json=excluded.stats_json,
                summary_text=excluded.summary_text,
                tokens_used=excluded.tokens_used
            """,
            (day, now, mode, json.dumps(stats, ensure_ascii=False), summary_text, int(tokens_used or 0)),
        )
        conn.commit()
        conn.close()
    return db_get_summary(day)


def db_insert_alert(stream, level, kind, title, detail, event_id, notified=False):
    ts = int(time.time())
    day = time.strftime("%Y-%m-%d", time.localtime(ts))
    with DB_LOCK:
        conn = _connect()
        cur = conn.execute(
            """
            INSERT INTO alert_events(ts, day, stream, level, kind, title, detail, event_id, notified)
            VALUES(?,?,?,?,?,?,?,?,?)
            """,
            (ts, day, stream, level, kind, title, detail, int(event_id or 0), 1 if notified else 0),
        )
        aid = cur.lastrowid
        conn.commit()
        conn.close()
    return aid

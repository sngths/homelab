"""Google Gemini Decision 1 视觉判定 + 每日看护日报文本总结调用封装。"""
import base64
import json
import time
import urllib.error
import urllib.request

from . import config


def _build_opener():
    handlers = []
    if config.GEMINI_PROXY:
        handlers.append(
            urllib.request.ProxyHandler({"https": config.GEMINI_PROXY, "http": config.GEMINI_PROXY})
        )
    return urllib.request.build_opener(*handlers)


def call_gemini_decision(media_bytes, mime_type, media_type, questions, resolution="low"):
    if not config.GEMINI_API_KEY:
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
        opener = _build_opener()
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/decisions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "x-goog-api-key": config.GEMINI_API_KEY,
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


def call_gemini_text_summary(day, stats, compact_segments):
    """基于结构化事件段（0 图片）调用 Gemini 文本模型生成温暖、准确、简洁的中文看护日报。"""
    if not config.GEMINI_API_KEY:
        raise RuntimeError("未配置 GEMINI_API_KEY")

    prompt_data = {
        "date": day,
        "kpi": stats,
        "timeline_segments": compact_segments[:80],
    }
    prompt_text = (
        "你是家庭宝宝看护助手。家中有一位不到2岁的宝宝，白天由奶奶照顾，客厅和主卧装有摄像头。\n"
        "请严格依据下面提供的当日结构化监控统计数据与时间段（不要编造任何未出现的时间或数字），"
        "用自然、温暖、简洁的中文写一份看护小结（140~240字，不要重复写大标题，直接分3~4条要点）：\n"
        "1. 总体作息与活动概览（最早/最晚活动、客厅陪玩/喂饭、主卧估算睡眠时长，如正在睡眠请说明）；\n"
        "2. 宝宝独自在场情况（明确区分持续独自和短暂单帧离框，避免把奶奶短暂转身夸大为风险）；\n"
        "3. 安全/床沿/门冰箱提醒情况（如有具体列出时间与房间，无则明确说明无高危告警）；\n"
        "4. 如记录区间较短，一句话说明目前统计时段。\n\n"
        f"结构化数据：\n{json.dumps(prompt_data, ensure_ascii=False)}"
    )

    models_to_try = [
        config.GEMINI_SUMMARY_MODEL,
        "gemini-3-flash-preview",
        "gemini-2.5-flash",
        "gemini-3.1-flash-lite",
        "gemini-flash-latest",
    ]
    seen = set()
    ordered_models = []
    for m in models_to_try:
        if m and m not in seen:
            seen.add(m)
            ordered_models.append(m)

    payload = {
        "contents": [{"parts": [{"text": prompt_text}]}],
        "generationConfig": {
            "temperature": 0.3,
            "maxOutputTokens": 700,
            "thinkingConfig": {"thinkingBudget": 0},
        },
    }

    last_err = None
    for model in ordered_models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
            opener = _build_opener()
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "x-goog-api-key": config.GEMINI_API_KEY,
                    "Content-Type": "application/json",
                    "Connection": "close",
                },
                method="POST",
            )
            try:
                with opener.open(req, timeout=25) as resp:
                    body = json.loads(resp.read().decode("utf-8", "ignore"))
                cands = body.get("candidates") or []
                parts = ((cands[0].get("content") or {}).get("parts") or []) if cands else []
                text = "".join(p.get("text", "") for p in parts).strip()
                usage = body.get("usageMetadata") or {}
                tokens = int(usage.get("totalTokenCount") or 0)
                if text:
                    return text, tokens, model
            except urllib.error.HTTPError as e:
                err_txt = e.read().decode("utf-8", "ignore")[:250]
                last_err = RuntimeError(f"{model} HTTP {e.code}: {err_txt}")
                if attempt == 0 and (e.code >= 500 or "location is not supported" in err_txt.lower()):
                    time.sleep(1.0)
                    continue
                break
            except Exception as e:
                last_err = e
                break
    raise last_err or RuntimeError("每日总结 AI 生成失败")

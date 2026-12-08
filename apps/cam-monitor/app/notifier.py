"""推送通道抽象层（默认关闭；后续与用户对齐通道与防骚扰策略后即可一键启用）。"""
import json
import urllib.request


def dispatch_alert(cfg, alert_obj):
    """发送告警通知。当前 notifications.enabled 默认为 False，仅保留标准接口。"""
    ncfg = cfg.get("notifications") or {}
    if not ncfg.get("enabled"):
        return False

    sent = False
    channels = ncfg.get("channels") or {}

    # 1. Home Assistant mobile_app 推送（如 iPhone 原生通知）
    ha = channels.get("ha") or {}
    if ha.get("enabled") and ha.get("url") and ha.get("token") and ha.get("service"):
        try:
            service = str(ha["service"]).lstrip("/")
            url = f"{str(ha['url']).rstrip('/')}/api/services/{service}"
            payload = {
                "title": alert_obj.get("title", "家庭看护告警"),
                "message": alert_obj.get("detail", ""),
            }
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {ha['token']}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8):
                sent = True
        except Exception:
            pass

    # 2. 企业微信群机器人 Webhook
    wecom = channels.get("wecom") or {}
    if wecom.get("enabled") and wecom.get("webhook"):
        try:
            content = f"**{alert_obj.get('title', '家庭看护提醒')}**\n{alert_obj.get('detail', '')}"
            payload = {"msgtype": "markdown", "markdown": {"content": content}}
            req = urllib.request.Request(
                wecom["webhook"],
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=8):
                sent = True
        except Exception:
            pass

    return sent

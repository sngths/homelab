"""家庭看护 AI 监控服务入口。"""
import threading

from . import config, db, engine, web


def main():
    config.ensure_dirs()
    db.init_db()
    # 保存一份规范化后的分房 config.json（首次启动或旧版迁移时生效）
    with config.CFG_LOCK:
        config.save_cfg(config.CFG)

    threading.Thread(target=engine.supervisor_loop, daemon=True, name="supervisor").start()
    threading.Thread(target=engine.summary_scheduler_loop, daemon=True, name="daily-summary").start()
    web.run_server()


if __name__ == "__main__":
    main()

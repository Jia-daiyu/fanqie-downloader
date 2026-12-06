"""QQ 机器人启动入口。

用法：
    python qqbot/run.py                    # 读 qqbot/config.json
    python qqbot/run.py --config my.json
    python qqbot/run.py --check            # 只检测 OneBot 连通性
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qqbot.onebot import OneBot  # noqa: E402
from qqbot.server import serve  # noqa: E402
from qqbot.settings import Settings  # noqa: E402

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="qqbot", description="番茄小说 QQ 机器人")
    parser.add_argument("--config", default=str(ROOT / "qqbot" / "config.json"))
    parser.add_argument("--port", type=int, help="覆盖监听端口")
    parser.add_argument("--api", help="覆盖 OneBot HTTP API 地址")
    parser.add_argument("--prefix", help="覆盖指令前缀")
    parser.add_argument("--check", action="store_true", help="只检测 OneBot 连通性")
    args = parser.parse_args(argv)

    cfg_path = Path(args.config)
    if not cfg_path.exists():
        print(f"[qqbot] 缺少配置文件 {cfg_path}\n"
              f"        先复制 qqbot/config.example.json 为 qqbot/config.json 再改",
              file=sys.stderr)
        return 2
    cfg = Settings.load(cfg_path)
    if args.port:
        cfg.listen_port = args.port
    if args.api:
        cfg.onebot_api = args.api
    if args.prefix:
        cfg.prefix = args.prefix

    api = OneBot(cfg.onebot_api, cfg.token)
    if args.check:
        try:
            info = api.login_info()
            data = info.get("data") or {}
            print(f"[qqbot] OneBot 正常：QQ {data.get('user_id')} "
                  f"({data.get('nickname')})")
            return 0
        except Exception as exc:  # noqa: BLE001
            print(f"[qqbot] OneBot 连接失败：{exc}", file=sys.stderr)
            return 1

    if cfg.use_official():
        import threading

        from qqbot.jobs import JobManager
        from qqbot.official_run import OfficialRunner

        # 机器人 + 网页共用同一个任务队列，网页才能查到机器人提交的任务
        jobs = JobManager(cfg)
        runner = OfficialRunner(cfg, jobs=jobs)
        if getattr(cfg, "web_enabled", True):
            try:
                from webui.server import serve as serve_web

                threading.Thread(
                    target=serve_web,
                    args=(cfg, cfg.web_host, cfg.web_port,
                          getattr(cfg, "web_password", "")),
                    kwargs={"jobs": jobs},
                    daemon=True,
                ).start()
                print(f"[qqbot] 网页控制台 http://{cfg.web_host}:{cfg.web_port}",
                      flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f"[qqbot] 网页控制台启动失败: {exc}", file=sys.stderr)
        runner.start()
        return 0

    serve(cfg)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

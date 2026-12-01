from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile

from sentinel import metrics
from sentinel.config import get_settings


def _logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)


def cmd_api(args: argparse.Namespace) -> None:
    import uvicorn

    if args.workers > 1 and "PROMETHEUS_MULTIPROC_DIR" not in os.environ:
        # Workers inherit this and write metrics to shared files, so any worker's /metrics covers all of them.
        os.environ["PROMETHEUS_MULTIPROC_DIR"] = tempfile.mkdtemp(prefix="sentinel-metrics-")
    uvicorn.run(
        "sentinel.api.app:create_app",
        factory=True,
        host=args.host,
        port=args.port,
        proxy_headers=True,
        workers=args.workers,
        log_level="info",
    )


def cmd_worker(args: argparse.Namespace) -> None:
    settings = get_settings()
    metrics.serve(args.metrics_port or settings.metrics_port)
    if args.command == "poller":
        from sentinel.services.poller import poll_forever as run
    elif args.command == "processor":
        from sentinel.services.processor import run_processor as run
    else:
        from sentinel.services.notifier import run_notifier as run
    asyncio.run(run(settings))


def cmd_migrate(_: argparse.Namespace) -> None:
    from alembic import command
    from alembic.config import Config

    command.upgrade(Config("alembic.ini"), "head")


def cmd_backtest(args: argparse.Namespace) -> None:
    from sentinel.backtest.runner import run_archive_backtest, run_synthetic_backtest

    if args.source == "synthetic":
        report = run_synthetic_backtest(seeds=args.seeds, hours=args.hours)
    else:
        report = asyncio.run(run_archive_backtest(get_settings(), args.start, args.end))
    out = json.dumps(report, indent=2, default=str)
    if args.output:
        with open(args.output, "w") as f:
            f.write(out)
    print(out)


def main(argv: list[str] | None = None) -> None:
    _logging()
    p = argparse.ArgumentParser(prog="sentinel")
    sub = p.add_subparsers(dest="command", required=True)

    api = sub.add_parser("api", help="run the HTTP/WebSocket API")
    api.add_argument("--host", default="0.0.0.0")
    api.add_argument("--port", type=int, default=8000)
    api.add_argument("--workers", type=int, default=1)
    api.set_defaults(func=cmd_api)

    for name in ("poller", "processor", "notifier"):
        w = sub.add_parser(name, help=f"run the {name}")
        w.add_argument("--metrics-port", type=int, default=0)
        w.set_defaults(func=cmd_worker)

    sub.add_parser("migrate", help="apply database migrations").set_defaults(func=cmd_migrate)

    bt = sub.add_parser("backtest", help="score the detector against known interference")
    bt.add_argument("source", choices=["synthetic", "archive"])
    bt.add_argument("--seeds", type=int, default=10)
    bt.add_argument("--hours", type=float, default=4)
    bt.add_argument("--start", help="archive start (ISO time)")
    bt.add_argument("--end", help="archive end (ISO time)")
    bt.add_argument("--output")
    bt.set_defaults(func=cmd_backtest)

    args = p.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    sys.exit(main())

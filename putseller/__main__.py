"""Command line: python -m putseller run | report | screen | day | study | fetch | watch | replay"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from . import daily, intraday, paper, report, screen, store, study, watch
from .config import load_rules
from .models import load_snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="putseller")
    parser.add_argument("--db", default="data/paper.db", help="log database")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="mark open paper positions, then scan a snapshot")
    run.add_argument("snapshot", help="snapshot JSON file")
    run.add_argument("--rules", default="rules.toml")

    sub.add_parser("report", help="summarize the whole log")

    scr = sub.add_parser("screen", help="propose a stock universe from a saved scanner result")
    scr.add_argument("scan", help="scanner result JSON (data/screens/<date>.json)")
    scr.add_argument("--config", default="screen.toml")
    scr.add_argument("--rules", default="rules.toml", help="where the current universe is read")
    scr.add_argument("--apply", action="store_true",
                     help="write the proposed universe into rules.toml and strategies/*.toml")

    day = sub.add_parser("day", help="52-week position and market-relative table for a snapshot")
    day.add_argument("snapshot")

    stu = sub.add_parser("study", help="how day-timing measures fared on a snapshot's history")
    stu.add_argument("snapshot")

    fetch = sub.add_parser("fetch", help="write a daily snapshot from Interactive Brokers")
    wat = sub.add_parser("watch", help="record intraday quotes from IBKR and alert on spikes")
    for p in (fetch, wat):
        p.add_argument("--rules", default="rules.toml")
        p.add_argument("--ibkr", default="ibkr.toml")
    fetch.add_argument("--out", help="output file (default data/snapshots/<time>.json)")
    wat.add_argument("--context", required=True, help="a recent daily snapshot from `fetch`")
    wat.add_argument("--config", default="intraday.toml")

    rep = sub.add_parser("replay", help="run the spike detector over recorded ticks")
    rep.add_argument("ticks", nargs="+", help="data/intraday/<date>.jsonl files")
    rep.add_argument("--context", required=True, help="snapshot with daily history")
    rep.add_argument("--config", default="intraday.toml")

    mk = sub.add_parser("mock", help="write the golden synthetic dataset")
    mk.add_argument("--out", default="data/mock/golden")

    args = parser.parse_args(argv)
    if args.command == "mock":
        from .mock import golden
        print(f"wrote {golden.write(Path('.'), Path(args.out))} files to {args.out}")
        return 0
    if args.command in ("day", "study", "fetch", "watch", "replay"):
        try:
            return _market_command(args)
        except (ValueError, KeyError, OSError) as err:
            print(f"error: {err}", file=sys.stderr)
            return 1
    if args.command == "screen":
        targets = [Path(args.rules), *sorted(Path("strategies").glob("*.toml"))] if args.apply else None
        print(screen.run(args.scan, args.config, args.rules, targets))
        return 0
    conn = store.connect(args.db)
    try:
        if args.command == "run":
            try:
                result = paper.run(conn, load_snapshot(args.snapshot),
                                   load_rules(args.rules), args.snapshot)
            except (ValueError, KeyError, OSError) as err:
                print(f"error: {err}", file=sys.stderr)
                return 1
            print(report.format_run(result))
        else:
            print(report.format_report(conn))
    finally:
        conn.close()
    return 0


def _market_command(args) -> int:
    if args.command == "day":
        snap = load_snapshot(args.snapshot)
        print(daily.table([daily.for_ticker(snap, t) for t in snap.tickers.values()]))
    elif args.command == "study":
        print(study.report(study.observations(load_snapshot(args.snapshot))))
    elif args.command == "replay":
        context = load_snapshot(args.context)
        ticks = intraday.load_ticks(args.ticks)
        # Baselines use closes before the first recorded day: no look-ahead.
        base = watch.baselines(context, ticks[0].t.date() if ticks else None)
        print(intraday.format_replay(*intraday.replay(ticks, base, intraday.load_config(args.config))))
    else:
        _ibkr_command(args)
    return 0


def _ibkr_command(args) -> None:
    from .feeds import ibkr

    rules = load_rules(args.rules)
    cfg = ibkr.load_config(args.ibkr)
    universe = sorted(rules.universe)
    if args.command == "watch":
        settings = intraday.load_config(args.config)
        context = load_snapshot(args.context)
        if cfg["market_data_type"] != 1:
            raise ValueError("watch needs live data: set market_data_type = 1 in ibkr.toml")
        if (datetime.now(ibkr.NEW_YORK).date() - context.date).days > 4:
            raise ValueError("context snapshot is more than 4 days old: run `fetch` first")
        floor = settings.get("watch_tickers_min_score", 0)
        universe = [n for n in universe if n in context.tickers and (
            floor <= 0 or (daily.for_ticker(context, context.tickers[n]).score or -1) >= floor)]
    feed = ibkr.Feed(cfg)
    feed.connect()
    try:
        now = feed.now()
        if args.command == "fetch":
            need = ibkr.tracked(sorted(Path("data").glob("paper*.db")))
            snap = feed.snapshot(universe, need["tickers"], need["puts"],
                                 ibkr.load_earnings("data/earnings.toml", now.date()),
                                 need["lots"], need["calls"])
            out = Path(args.out or f"data/snapshots/{now:%Y-%m-%dT%H%M}.json")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps(snap))
            for w in feed.warnings:
                print("warning:", w)
            print(out)
        else:
            want = settings["contract"]
            watched = feed.watch_list(universe, want["dte_min"], want["dte_max"])
            print(f"watching {', '.join(watched)}; Ctrl-C to stop")
            try:
                watch.watch(lambda: feed.ticks(watched), context, rules, settings,
                            Path("data/intraday"), feed.ib.sleep,
                            lambda: datetime.now(ibkr.NEW_YORK),
                            history=watch.log_history(Path(args.db), rules))
            except KeyboardInterrupt:
                print("stopped")
    finally:
        feed.close()


if __name__ == "__main__":
    sys.exit(main())

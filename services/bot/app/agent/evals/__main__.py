"""Run the agent evals.

    python -m app.agent.evals                    offline, scripted model (no network)
    python -m app.agent.evals --compare          offline: Phase 7 harness vs legacy harness
    python -m app.agent.evals --live             real provider from the environment / .env
    python -m app.agent.evals --live --compare   same model, new harness vs legacy harness
    python -m app.agent.evals --write-baseline   record the legacy offline score

Tools are side-effect free copies (see ``world.py``): a live run never sends a Telegram
message and never changes Hindsight, the LMS, the Drive or the bot database.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from app.agent.evals.scenarios import SCENARIOS
from app.agent.evals.suite import LEGACY, PHASE7, SuiteReport, dump, run_suite

BASELINE_PATH = Path(__file__).with_name("baseline.json")


def _load_env() -> dict[str, str]:
    env = dict(os.environ)
    path = Path(".env")
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                env.setdefault(key.strip(), value.strip().strip('"').strip("'"))
    return env


def _compare(new: SuiteReport, old: SuiteReport) -> str:
    def row(label: str, a: object, b: object) -> str:
        return f"  {label:<26}{a!s:>12}{b!s:>12}"

    return "\n".join(
        [
            f"Perbandingan            {old.harness:>12}{new.harness:>12}",
            row("skenario lulus", f"{old.passed}/{old.total}", f"{new.passed}/{new.total}"),
            row("cek lulus", f"{old.checks_passed}/{old.checks_total}", f"{new.checks_passed}/{new.checks_total}"),
            row("rata-rata langkah", f"{old.avg_steps:.2f}", f"{new.avg_steps:.2f}"),
            row("rata-rata panggilan tool", f"{old.avg_calls:.2f}", f"{new.avg_calls:.2f}"),
            row("tool ditawarkan", f"{old.avg_offered:.1f}", f"{new.avg_offered:.1f}"),
            row("waktu rata-rata (dtk)", f"{old.avg_seconds:.2f}", f"{new.avg_seconds:.2f}"),
        ]
    )


async def _main(args: argparse.Namespace) -> int:
    scenarios = tuple(s for s in SCENARIOS if not args.only or s.name in args.only)
    factory = None
    client = None
    if args.live:
        from app.agent.config import AgentConfig
        from app.agent.llm import LlmClient
        from app.config import Settings

        cfg = AgentConfig.from_settings(Settings.from_env(_load_env()))
        if not cfg.enabled:
            print("Tidak ada provider dengan key dan model di environment.", file=sys.stderr)
            return 2
        client = LlmClient(cfg)
        factory = lambda _sc: client  # noqa: E731
    try:
        if args.write_baseline:
            report = await run_suite(LEGACY, scenarios)
            dump(report, str(BASELINE_PATH))
            print(report.format())
            print(f"Baseline ditulis ke {BASELINE_PATH}")
            return 0
        new = await run_suite(PHASE7, scenarios, factory)
        print(new.format())
        old = None
        if args.compare:
            old = await run_suite(LEGACY, scenarios, factory)
            print()
            print(old.format())
            print()
            print(_compare(new, old))
        if args.out:
            payload = {"new": new.to_dict()}
            if old is not None:
                payload["legacy"] = old.to_dict()
            Path(args.out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Laporan ditulis ke {args.out}")
        return 0 if new.passed == new.total else 1
    finally:
        if client is not None:
            await client.aclose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.agent.evals", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="use the real provider (manual only)")
    parser.add_argument("--compare", action="store_true", help="also run the legacy harness")
    parser.add_argument("--only", nargs="*", help="scenario names to run")
    parser.add_argument("--out", help="write a JSON report to this file")
    parser.add_argument("--write-baseline", action="store_true", help="record the legacy offline score")
    raise SystemExit(asyncio.run(_main(parser.parse_args())))


if __name__ == "__main__":
    main()

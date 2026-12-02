from __future__ import annotations

import argparse
import json

from quantara.market_data.benchmark.remaining import (
    PublicProbeClient,
    run_remaining_source_probes,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Probe public Dukascopy and Kraken Phase 3G data access."
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=2,
        choices=range(1, 4),
        help="repeated Kraken OHLC requests per pair (default: 2)",
    )
    args = parser.parse_args()
    report = run_remaining_source_probes(PublicProbeClient(), passes=args.repeat)
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

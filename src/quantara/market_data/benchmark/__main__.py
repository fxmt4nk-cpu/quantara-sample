from __future__ import annotations

import argparse
import json

from quantara.market_data.benchmark.runner import (
    BenchmarkHttpClient,
    run_coinbase_benchmark,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fetch a bounded Coinbase historical sample and run Quantara 3E/3F."
    )
    parser.add_argument(
        "--repeat",
        type=int,
        default=2,
        choices=range(1, 4),
        help="number of complete retrieval passes for reproducibility comparison (default: 2)",
    )
    args = parser.parse_args()
    client = BenchmarkHttpClient()
    report = run_coinbase_benchmark(client, repeat_count=args.repeat)
    print(json.dumps(report, indent=2, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

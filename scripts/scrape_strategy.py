#!/usr/bin/env python3
"""Lightweight Pre-Filter Web & Code Scraper for Hermes Strategy Discovery (Option 1).

Fetches trading strategies from URLs, GitHub repos, or TradingView PineScripts,
strips HTML boilerplate, and extracts a distilled ~400-word strategy summary
to fit within free LLM token limits (e.g. Groq 8,000 TPM).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from uuid import uuid4

_repo_root = Path(__file__).resolve().parent.parent
_src_dir = _repo_root / "src"
if str(_src_dir) not in sys.path:
    sys.path.insert(0, str(_src_dir))

try:
    from quantara.strategies.templates import (
        build_bollinger_reentry_spec,
        build_donchian_breakout_spec,
        build_ema_cross_spec,
        build_rsi_reversion_spec,
    )
except ImportError:
    build_ema_cross_spec = None  # type: ignore[assignment]


class HTMLTextExtractor(HTMLParser):
    """Clean text extractor stripping tags, scripts, and styles."""

    def __init__(self) -> None:
        super().__init__()
        self.reset()
        self.fed: list[str] = []
        self._ignore = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript", "nav", "footer", "header"):
            self._ignore = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "nav", "footer", "header"):
            self._ignore = False

    def handle_data(self, data: str) -> None:
        if not self._ignore and data.strip():
            self.fed.append(data.strip())

    def get_text(self) -> str:
        return " ".join(self.fed)


def fetch_jina_markdown(url: str, timeout: int = 15) -> str:
    """Fetch clean markdown via Jina Reader (free proxy: r.jina.ai)."""
    jina_url = f"https://r.jina.ai/{url}"
    req = urllib.request.Request(
        jina_url,
        headers={"User-Agent": "Quantara-Researcher/1.0"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return response.read().decode("utf-8", errors="replace")


def fetch_raw_url(url: str, timeout: int = 15) -> str:
    """Direct fetch with HTML stripping fallback."""
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw_html = response.read().decode("utf-8", errors="replace")

    extractor = HTMLTextExtractor()
    extractor.feed(raw_html)
    return extractor.get_text()


def distill_trading_rules(raw_text: str, max_words: int = 400) -> str:
    """Filter noise and isolate trading logic keywords (indicators, entry, exit, stop)."""
    lines = raw_text.split("\n")
    keywords = re.compile(
        r"(ema|sma|rsi|macd|atr|bollinger|donchian|ict|fvg|order block|"
        r"entry|exit|stop loss|take profit|buy|sell|long|short|cross|period|"
        r"timeframe|target|reversion|breakout|risk)",
        re.IGNORECASE,
    )

    relevant_lines: list[str] = []
    for line in lines:
        cleaned = line.strip()
        if len(cleaned) < 15:
            continue
        if keywords.search(cleaned):
            relevant_lines.append(cleaned)

    combined = " ".join(relevant_lines)
    words = combined.split()
    if len(words) > max_words:
        words = words[:max_words]

    return " ".join(words)


def main() -> None:
    parser = argparse.ArgumentParser(description="Pre-filter strategy scraper for Hermes Agent")
    parser.add_argument("--url", type=str, help="Target URL or GitHub raw code link")
    parser.add_argument("--file", type=str, help="Local PineScript or python strategy file")
    parser.add_argument(
        "--out", type=str, default="/tmp/scraped_strategy.txt", help="Output text path"
    )
    parser.add_argument(
        "--export-spec", type=str, default=None, help="Export canonical StrategySpec JSON path"
    )
    parser.add_argument("--max-words", type=int, default=400, help="Maximum word count cap")
    args = parser.parse_args()

    content = ""
    if args.file:
        content = Path(args.file).read_text(encoding="utf-8")
    elif args.url:
        try:
            # Try Jina reader first for clean markdown
            content = fetch_jina_markdown(args.url)
        except Exception:
            # Fallback to direct fetch
            try:
                content = fetch_raw_url(args.url)
            except Exception as exc:
                print(json.dumps({"error": f"Failed to fetch {args.url}: {exc}"}), file=sys.stderr)
                sys.exit(1)
    else:
        print("Error: Specify either --url or --file", file=sys.stderr)
        sys.exit(2)

    distilled = distill_trading_rules(content, max_words=args.max_words)
    Path(args.out).write_text(distilled, encoding="utf-8")

    spec_path = None
    if args.export_spec and build_ema_cross_spec is not None:
        # Detect periods from distilled text
        fast_m = re.search(
            r"EMA_SHORT_TERM\s*=\s*(\d+)|ema[_\s]*fast[_\s]*(\d+)|ema.*?(\d+).*?cross",
            distilled,
            re.IGNORECASE,
        )
        slow_m = re.search(
            r"EMA_MEDIUM_TERM\s*=\s*(\d+)|ema[_\s]*slow[_\s]*(\d+)", distilled, re.IGNORECASE
        )

        fast_p = int(fast_m.group(1) or fast_m.group(2) or 5) if fast_m else 8
        slow_p = int(slow_m.group(1) or slow_m.group(2) or 21) if slow_m else 21
        if fast_p >= slow_p:
            slow_p = fast_p + 10

        spec = build_ema_cross_spec(
            strategy_key="scraped_alpha_spec",
            hypothesis_id=uuid4(),
            hypothesis_lineage_id=uuid4(),
            fast_period=fast_p,
            slow_period=slow_p,
        )
        Path(args.export_spec).write_text(spec.to_json(), encoding="utf-8")
        spec_path = args.export_spec

    result = {
        "source": args.url or args.file,
        "raw_chars": len(content),
        "distilled_words": len(distilled.split()),
        "output_path": args.out,
        "preview": distilled[:200] + ("..." if len(distilled) > 200 else ""),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()

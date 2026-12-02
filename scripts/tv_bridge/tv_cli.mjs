#!/usr/bin/env node
/**
 * TradingView Data & Screener Bridge CLI for Quantara.
 * Connects to TradingView WebSocket & Screener endpoints via @mathieuc/tradingview.
 */
import { getCandles, getScreener } from '@mathieuc/tradingview/data';
import { writeFileSync } from 'node:fs';

function parseArgs() {
  const args = process.argv.slice(2);
  const command = args[0];
  const options = {};
  for (let i = 1; i < args.length; i++) {
    if (args[i].startsWith('--')) {
      const key = args[i].slice(2);
      const val = (i + 1 < args.length && !args[i + 1].startsWith('--')) ? args[++i] : true;
      options[key] = val;
    }
  }
  return { command, options };
}

async function handleCandles(opts) {
  const symbol = opts.symbol || 'OANDA:EURUSD';
  const timeframe = String(opts.timeframe || '15');
  const count = parseInt(opts.count || '5000', 10);
  const outPath = opts.out;

  const credentials = (process.env.TRADINGVIEW_SESSION && process.env.TRADINGVIEW_SIGNATURE)
    ? { session: process.env.TRADINGVIEW_SESSION, signature: process.env.TRADINGVIEW_SIGNATURE }
    : undefined;

  const candles = await getCandles({
    symbol,
    timeframe,
    count,
    credentials,
  });

  const payload = JSON.stringify(candles);
  if (outPath) {
    writeFileSync(outPath, payload, 'utf-8');
    console.error(`Wrote ${candles.length} candles to ${outPath}`);
  } else {
    process.stdout.write(payload);
  }
}

async function handleScreener(opts) {
  const market = opts.market || 'forex';
  const limit = parseInt(opts.limit || '20', 10);
  const minVol = parseFloat(opts['min-volume'] || '0');
  const minPrice = parseFloat(opts['min-price'] || '0');
  const outPath = opts.out;

  const columns = ['name', 'close', 'change', 'volume', 'RSI', 'MACD.macd'];
  const filter = [];
  if (minVol > 0) {
    filter.push({ left: 'volume', operation: 'greater', right: minVol });
  }
  if (minPrice > 0) {
    filter.push({ left: 'close', operation: 'greater', right: minPrice });
  }

  const page = await getScreener({
    market,
    columns,
    filter: filter.length > 0 ? filter : undefined,
    sort: { sortBy: 'change', sortOrder: 'desc' },
    range: [0, limit],
  });

  const results = (page.rows || []).map((row) => ({
    symbol: row.symbol,
    name: row.values.name,
    close: row.values.close,
    change_pct: row.values.change,
    volume: row.values.volume,
    rsi: row.values.RSI,
    macd: row.values['MACD.macd'],
  }));

  const payload = JSON.stringify({
    total_count: page.totalCount,
    market,
    results,
  });

  if (outPath) {
    writeFileSync(outPath, payload, 'utf-8');
    console.error(`Wrote ${results.length} screener items to ${outPath}`);
  } else {
    process.stdout.write(payload);
  }
}

async function main() {
  const { command, options } = parseArgs();
  if (command === 'candles') {
    await handleCandles(options);
  } else if (command === 'screener') {
    await handleScreener(options);
  } else {
    console.error('Usage: node tv_cli.mjs [candles|screener] [--options]');
    process.exit(1);
  }
}

main().catch((err) => {
  console.error('Bridge Error:', err.message);
  process.exit(1);
});

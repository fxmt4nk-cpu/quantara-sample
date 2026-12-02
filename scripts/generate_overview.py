import os

html_content = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0, maximum-scale=1.0, user-scalable=no">
  <title>QUANTARA — Institutional Quantitative Fund OS</title>
  <style>
    :root {
      --bg: #050811;
      --card-bg: rgba(15, 23, 42, 0.75);
      --card-border: rgba(255, 255, 255, 0.08);
      --card-border-glow: rgba(56, 189, 248, 0.35);
      --text: #f8fafc;
      --text-muted: #94a3b8;
      --accent-green: #10b981;
      --accent-green-bg: rgba(16, 185, 129, 0.12);
      --accent-blue: #38bdf8;
      --accent-blue-bg: rgba(56, 189, 248, 0.12);
      --accent-gold: #f59e0b;
      --accent-gold-bg: rgba(245, 158, 11, 0.12);
      --accent-purple: #a855f7;
      --accent-purple-bg: rgba(168, 85, 247, 0.12);
      --accent-red: #ef4444;
      --accent-red-bg: rgba(239, 68, 68, 0.12);
      --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    }

    * {
      box-sizing: border-box;
      margin: 0;
      padding: 0;
      -webkit-tap-highlight-color: transparent;
    }

    body {
      background-color: var(--bg);
      color: var(--text);
      font-family: var(--font);
      line-height: 1.6;
      padding: 20px 16px 120px;
      overflow-x: hidden;
      background-image: 
        radial-gradient(circle at 10% 5%, rgba(56, 189, 248, 0.12) 0%, transparent 45%),
        radial-gradient(circle at 90% 40%, rgba(16, 185, 129, 0.1) 0%, transparent 45%),
        radial-gradient(circle at 50% 80%, rgba(168, 85, 247, 0.1) 0%, transparent 50%);
      background-attachment: fixed;
    }

    .container {
      max-width: 860px;
      margin: 0 auto;
    }

    /* Sticky Navigation Header */
    .top-nav {
      position: sticky;
      top: 10px;
      z-index: 1000;
      background: rgba(10, 15, 28, 0.88);
      backdrop-filter: blur(20px);
      -webkit-backdrop-filter: blur(20px);
      border: 1px solid var(--card-border);
      border-radius: 999px;
      padding: 10px 18px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      margin-bottom: 20px;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.6);
    }

    .nav-brand {
      font-size: 14px;
      font-weight: 850;
      letter-spacing: 1px;
      color: #fff;
      display: flex;
      align-items: center;
      gap: 10px;
    }

    .nav-dot {
      width: 9px;
      height: 9px;
      background: var(--accent-green);
      border-radius: 50%;
      box-shadow: 0 0 10px var(--accent-green);
      animation: pulse 2s infinite;
    }

    @keyframes pulse {
      0%, 100% { opacity: 1; transform: scale(1); }
      50% { opacity: 0.35; transform: scale(0.85); }
    }

    .nav-status {
      font-size: 11px;
      font-weight: 750;
      padding: 4px 12px;
      border-radius: 999px;
      background: var(--accent-green-bg);
      color: var(--accent-green);
      border: 1px solid rgba(16, 185, 129, 0.35);
      text-transform: uppercase;
      letter-spacing: 0.6px;
    }

    /* Live Ticker Bar */
    .live-ticker {
      background: rgba(15, 23, 42, 0.6);
      border: 1px solid var(--card-border);
      border-radius: 12px;
      padding: 8px 14px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      overflow-x: auto;
      white-space: nowrap;
      gap: 16px;
      margin-bottom: 24px;
      font-size: 12px;
      scrollbar-width: none;
    }
    .live-ticker::-webkit-scrollbar { display: none; }
    .ticker-item {
      display: flex;
      align-items: center;
      gap: 6px;
    }
    .ticker-sym { font-weight: 800; color: #fff; }
    .ticker-val { font-family: monospace; color: #cbd5e1; }
    .ticker-up { color: var(--accent-green); font-weight: 700; }
    .ticker-down { color: var(--accent-red); font-weight: 700; }
    .ticker-tag { 
      font-size: 9.5px;
      padding: 2px 6px;
      border-radius: 4px;
      background: rgba(255,255,255,0.06);
      color: var(--text-muted);
      text-transform: uppercase;
    }

    /* Hero */
    header {
      text-align: center;
      padding: 20px 8px 36px;
    }

    .hero-badge {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      font-size: 11px;
      font-weight: 800;
      color: var(--accent-blue);
      text-transform: uppercase;
      letter-spacing: 1.5px;
      padding: 5px 12px;
      border-radius: 999px;
      background: var(--accent-blue-bg);
      border: 1px solid rgba(56, 189, 248, 0.25);
      margin-bottom: 14px;
    }

    h1 {
      font-size: 44px;
      font-weight: 900;
      letter-spacing: -1.5px;
      line-height: 1.08;
      background: linear-gradient(135deg, #ffffff 30%, #cbd5e1 70%, #64748b 100%);
      -webkit-background-clip: text;
      -webkit-text-fill-color: transparent;
      margin-bottom: 14px;
    }

    .hero-tagline {
      font-size: 16.5px;
      color: #94a3b8;
      max-width: 660px;
      margin: 0 auto 30px;
      line-height: 1.55;
    }

    /* Executive Stat Grid */
    .stat-grid {
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 12px;
      margin-bottom: 36px;
    }
    @media (min-width: 640px) {
      .stat-grid {
        grid-template-columns: repeat(4, 1fr);
      }
    }

    .stat-card {
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 16px;
      padding: 18px 14px;
      backdrop-filter: blur(14px);
      -webkit-backdrop-filter: blur(14px);
      text-align: center;
      transition: border-color 0.2s, transform 0.2s;
    }
    .stat-card:hover {
      border-color: rgba(255, 255, 255, 0.2);
      transform: translateY(-2px);
    }

    .stat-num {
      font-size: 28px;
      font-weight: 900;
      line-height: 1.15;
    }

    .stat-num.blue { color: var(--accent-blue); }
    .stat-num.green { color: var(--accent-green); }
    .stat-num.gold { color: var(--accent-gold); }
    .stat-num.purple { color: var(--accent-purple); }

    .stat-label {
      font-size: 11px;
      color: var(--text-muted);
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.6px;
      margin-top: 6px;
    }

    /* Quick Filter Nav Tabs */
    .filter-tabs {
      display: flex;
      gap: 8px;
      overflow-x: auto;
      padding-bottom: 8px;
      margin-bottom: 30px;
      scrollbar-width: none;
    }
    .filter-tabs::-webkit-scrollbar { display: none; }
    .tab-btn {
      background: rgba(255, 255, 255, 0.04);
      border: 1px solid var(--card-border);
      color: #94a3b8;
      font-size: 12.5px;
      font-weight: 700;
      padding: 8px 16px;
      border-radius: 999px;
      white-space: nowrap;
      cursor: pointer;
      text-decoration: none;
      transition: all 0.2s;
    }
    .tab-btn:hover, .tab-btn.active {
      background: var(--accent-blue-bg);
      border-color: rgba(56, 189, 248, 0.4);
      color: #fff;
    }

    /* Section Headings */
    .section-title {
      font-size: 22px;
      font-weight: 850;
      color: #fff;
      display: flex;
      align-items: center;
      gap: 12px;
      margin: 50px 0 14px;
      letter-spacing: -0.4px;
    }

    .section-icon {
      font-size: 24px;
    }

    .section-desc {
      font-size: 14.5px;
      color: var(--text-muted);
      margin: -6px 0 24px;
      line-height: 1.55;
    }

    /* Cards */
    .card {
      background: var(--card-bg);
      border: 1px solid var(--card-border);
      border-radius: 20px;
      padding: 24px;
      margin-bottom: 22px;
      backdrop-filter: blur(18px);
      -webkit-backdrop-filter: blur(18px);
      transition: border-color 0.2s;
    }
    .card:hover {
      border-color: rgba(255, 255, 255, 0.15);
    }

    .card-header {
      display: flex;
      align-items: center;
      gap: 14px;
      margin-bottom: 16px;
    }

    .badge-icon {
      width: 44px;
      height: 44px;
      border-radius: 12px;
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 22px;
      flex-shrink: 0;
    }

    .badge-icon.blue { background: var(--accent-blue-bg); color: var(--accent-blue); }
    .badge-icon.green { background: var(--accent-green-bg); color: var(--accent-green); }
    .badge-icon.gold { background: var(--accent-gold-bg); color: var(--accent-gold); }
    .badge-icon.purple { background: var(--accent-purple-bg); color: var(--accent-purple); }
    .badge-icon.red { background: var(--accent-red-bg); color: var(--accent-red); }

    .card-title {
      font-size: 19px;
      font-weight: 850;
      color: #fff;
      letter-spacing: -0.2px;
    }

    .card-subtitle {
      font-size: 12.5px;
      color: var(--text-muted);
      font-weight: 500;
      margin-top: 2px;
    }

    .card-body {
      font-size: 14.5px;
      color: #cbd5e1;
      line-height: 1.65;
    }

    .card-body p {
      margin-bottom: 14px;
    }
    .card-body p:last-child {
      margin-bottom: 0;
    }

    .feature-list {
      list-style: none;
      margin: 16px 0 0;
    }

    .feature-list li {
      position: relative;
      padding-left: 22px;
      margin-bottom: 10px;
      font-size: 14px;
      color: #e2e8f0;
      line-height: 1.5;
    }

    .feature-list li::before {
      content: '✓';
      position: absolute;
      left: 0;
      color: var(--accent-green);
      font-weight: 900;
    }

    .pills-row {
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      margin-top: 18px;
    }

    .pill {
      font-size: 11px;
      font-weight: 700;
      padding: 4px 10px;
      border-radius: 999px;
      letter-spacing: 0.3px;
    }

    .pill.blue { background: var(--accent-blue-bg); color: var(--accent-blue); border: 1px solid rgba(56, 189, 248, 0.3); }
    .pill.green { background: var(--accent-green-bg); color: var(--accent-green); border: 1px solid rgba(16, 185, 129, 0.3); }
    .pill.gold { background: var(--accent-gold-bg); color: var(--accent-gold); border: 1px solid rgba(245, 158, 11, 0.3); }
    .pill.purple { background: var(--accent-purple-bg); color: var(--accent-purple); border: 1px solid rgba(168, 85, 247, 0.3); }
    .pill.red { background: var(--accent-red-bg); color: var(--accent-red); border: 1px solid rgba(239, 68, 68, 0.3); }

    /* Comparison Box (Good vs Bad) */
    .compare-container {
      display: grid;
      grid-template-columns: 1fr;
      gap: 14px;
      margin-bottom: 30px;
    }
    @media (min-width: 640px) {
      .compare-container {
        grid-template-columns: 1fr 1fr;
      }
    }

    .compare-box {
      border-radius: 18px;
      padding: 20px;
      backdrop-filter: blur(14px);
    }

    .compare-box.bad {
      background: rgba(239, 68, 68, 0.06);
      border: 1px solid rgba(239, 68, 68, 0.25);
    }

    .compare-box.good {
      background: rgba(16, 185, 129, 0.06);
      border: 1px solid rgba(16, 185, 129, 0.3);
    }

    .compare-badge {
      font-size: 12px;
      font-weight: 800;
      text-transform: uppercase;
      letter-spacing: 0.8px;
      margin-bottom: 10px;
      display: flex;
      align-items: center;
      gap: 6px;
    }
    .compare-box.bad .compare-badge { color: var(--accent-red); }
    .compare-box.good .compare-badge { color: var(--accent-green); }

    .compare-text {
      font-size: 13.5px;
      color: #cbd5e1;
      line-height: 1.55;
    }

    /* Strategy Archetype Grid */
    .archetype-grid {
      display: grid;
      grid-template-columns: 1fr;
      gap: 12px;
      margin-top: 16px;
    }
    @media (min-width: 600px) {
      .archetype-grid {
        grid-template-columns: 1fr 1fr;
      }
    }

    .archetype-item {
      background: rgba(255, 255, 255, 0.03);
      border: 1px solid rgba(255, 255, 255, 0.06);
      border-radius: 14px;
      padding: 14px 16px;
    }

    .arch-name {
      font-size: 14px;
      font-weight: 800;
      color: #fff;
      display: flex;
      align-items: center;
      gap: 8px;
      margin-bottom: 4px;
    }

    .arch-desc {
      font-size: 12.5px;
      color: #94a3b8;
      line-height: 1.45;
    }

    /* Risk Box */
    .risk-box {
      background: rgba(0, 0, 0, 0.3);
      border: 1px solid rgba(255, 255, 255, 0.07);
      border-radius: 16px;
      padding: 16px;
      margin-top: 16px;
    }

    .risk-box-header {
      font-size: 12px;
      font-weight: 800;
      color: var(--accent-gold);
      text-transform: uppercase;
      letter-spacing: 0.8px;
      margin-bottom: 12px;
      display: flex;
      align-items: center;
      gap: 6px;
    }

    .risk-rule {
      display: flex;
      align-items: flex-start;
      gap: 12px;
      padding: 10px 0;
      border-bottom: 1px solid rgba(255, 255, 255, 0.05);
    }
    .risk-rule:last-child {
      border-bottom: none;
      padding-bottom: 2px;
    }

    .rule-tag {
      font-size: 10.5px;
      font-weight: 800;
      padding: 3px 8px;
      border-radius: 6px;
      white-space: nowrap;
      text-transform: uppercase;
    }
    .rule-tag.red { background: var(--accent-red-bg); color: var(--accent-red); }
    .rule-tag.gold { background: var(--accent-gold-bg); color: var(--accent-gold); }
    .rule-tag.green { background: var(--accent-green-bg); color: var(--accent-green); }
    .rule-tag.blue { background: var(--accent-blue-bg); color: var(--accent-blue); }

    .rule-body {
      font-size: 13px;
      color: #cbd5e1;
      line-height: 1.45;
    }

    /* Visual Trade Walkthrough */
    .trade-visual-card {
      background: linear-gradient(180deg, rgba(15, 23, 42, 0.9) 0%, rgba(10, 15, 28, 0.9) 100%);
      border: 1px solid rgba(56, 189, 248, 0.25);
      border-radius: 20px;
      padding: 24px;
      margin: 24px 0 36px;
      position: relative;
      overflow: hidden;
    }

    .trade-visual-card::before {
      content: "";
      position: absolute;
      top: 0; right: 0; width: 220px; height: 220px;
      background: radial-gradient(circle, rgba(56, 189, 248, 0.15) 0%, transparent 70%);
      pointer-events: none;
    }

    .trade-steps-flow {
      display: flex;
      flex-direction: column;
      gap: 14px;
      margin-top: 20px;
    }

    .trade-step-item {
      background: rgba(255, 255, 255, 0.03);
      border: 1px solid rgba(255, 255, 255, 0.06);
      border-radius: 14px;
      padding: 16px;
      display: flex;
      gap: 14px;
      align-items: flex-start;
      position: relative;
    }

    .t-step-num {
      width: 32px;
      height: 32px;
      border-radius: 50%;
      background: var(--accent-blue-bg);
      border: 1px solid rgba(56, 189, 248, 0.35);
      color: var(--accent-blue);
      display: flex;
      align-items: center;
      justify-content: center;
      font-weight: 850;
      font-size: 13px;
      flex-shrink: 0;
    }

    .t-step-content {
      flex: 1;
    }

    .t-step-title {
      font-size: 14.5px;
      font-weight: 800;
      color: #fff;
      margin-bottom: 4px;
      display: flex;
      align-items: center;
      justify-content: space-between;
    }

    .t-step-tag {
      font-size: 10.5px;
      padding: 2px 8px;
      border-radius: 999px;
      font-weight: 700;
    }

    .t-step-desc {
      font-size: 13px;
      color: #94a3b8;
      line-height: 1.45;
    }

    /* Simulated Telegram Chat UI */
    .tg-chat-frame {
      background: #0f172a;
      border: 1px solid rgba(255, 255, 255, 0.1);
      border-radius: 20px;
      overflow: hidden;
      margin: 20px 0 36px;
      box-shadow: 0 15px 35px rgba(0, 0, 0, 0.5);
    }

    .tg-header {
      background: #1e293b;
      padding: 12px 16px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      border-bottom: 1px solid rgba(255, 255, 255, 0.05);
    }

    .tg-bot-info {
      display: flex;
      align-items: center;
      gap: 10px;
    }

    .tg-bot-avatar {
      width: 36px;
      height: 36px;
      border-radius: 50%;
      background: linear-gradient(135deg, #2563eb, #38bdf8);
      display: flex;
      align-items: center;
      justify-content: center;
      font-size: 18px;
    }

    .tg-bot-name {
      font-size: 13.5px;
      font-weight: 800;
      color: #fff;
    }

    .tg-bot-status {
      font-size: 11px;
      color: var(--accent-green);
    }

    .tg-body {
      padding: 18px 14px;
      display: flex;
      flex-direction: column;
      gap: 14px;
      background: #0b1120;
    }

    .tg-bubble {
      max-width: 90%;
      border-radius: 16px;
      padding: 12px 14px;
      font-size: 13px;
      line-height: 1.45;
    }

    .tg-bubble.bot {
      background: #1e293b;
      color: #f1f5f9;
      border-bottom-left-radius: 4px;
      align-self: flex-start;
      border: 1px solid rgba(255, 255, 255, 0.06);
    }

    .tg-bubble.user {
      background: #2563eb;
      color: #fff;
      border-bottom-right-radius: 4px;
      align-self: flex-end;
    }

    .tg-time {
      font-size: 10px;
      color: #64748b;
      margin-top: 4px;
      text-align: right;
    }

    .tg-action-btn-row {
      display: flex;
      gap: 8px;
      margin-top: 10px;
    }

    .tg-action-btn {
      flex: 1;
      background: rgba(56, 189, 248, 0.15);
      border: 1px solid rgba(56, 189, 248, 0.3);
      color: var(--accent-blue);
      font-size: 11.5px;
      font-weight: 750;
      padding: 8px 10px;
      border-radius: 8px;
      text-align: center;
    }

    /* Comparison Table Matrix */
    .table-wrapper {
      overflow-x: auto;
      margin: 18px 0 30px;
      border-radius: 16px;
      border: 1px solid var(--card-border);
    }

    table.quant-table {
      width: 100%;
      border-collapse: collapse;
      font-size: 13px;
      text-align: left;
      background: var(--card-bg);
    }

    table.quant-table th {
      background: rgba(30, 41, 59, 0.8);
      color: #fff;
      font-weight: 800;
      padding: 12px 14px;
      text-transform: uppercase;
      font-size: 11px;
      letter-spacing: 0.6px;
      border-bottom: 1px solid var(--card-border);
    }

    table.quant-table td {
      padding: 12px 14px;
      border-bottom: 1px solid rgba(255, 255, 255, 0.04);
      color: #cbd5e1;
      vertical-align: top;
      line-height: 1.45;
    }

    table.quant-table tr:last-child td {
      border-bottom: none;
    }

    .table-check { color: var(--accent-green); font-weight: 800; }
    .table-cross { color: var(--accent-red); font-weight: 800; }

    /* Interactive Calculator Widget */
    .calc-card {
      background: linear-gradient(135deg, rgba(30, 41, 59, 0.8) 0%, rgba(15, 23, 42, 0.9) 100%);
      border: 1px solid rgba(56, 189, 248, 0.35);
      border-radius: 20px;
      padding: 24px;
      margin: 24px 0 36px;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.4);
    }

    .calc-header {
      font-size: 17px;
      font-weight: 850;
      color: #fff;
      display: flex;
      align-items: center;
      gap: 10px;
      margin-bottom: 14px;
    }

    .calc-row {
      display: flex;
      flex-direction: column;
      gap: 8px;
      margin-bottom: 16px;
    }
    @media (min-width: 600px) {
      .calc-row {
        flex-direction: row;
        align-items: center;
        justify-content: space-between;
      }
    }

    .calc-label {
      font-size: 13px;
      font-weight: 700;
      color: #cbd5e1;
    }

    .calc-select, .calc-input {
      background: #0b1120;
      border: 1px solid rgba(255, 255, 255, 0.15);
      border-radius: 10px;
      color: #fff;
      font-size: 14px;
      font-weight: 700;
      padding: 8px 14px;
      width: 100%;
      max-width: 240px;
    }

    .calc-results-grid {
      display: grid;
      grid-template-columns: repeat(2, 1fr);
      gap: 10px;
      margin-top: 18px;
      padding-top: 18px;
      border-top: 1px solid rgba(255, 255, 255, 0.08);
    }
    @media (min-width: 640px) {
      .calc-results-grid {
        grid-template-columns: repeat(4, 1fr);
      }
    }

    .calc-res-item {
      background: rgba(0, 0, 0, 0.25);
      border: 1px solid rgba(255, 255, 255, 0.05);
      border-radius: 12px;
      padding: 12px;
      text-align: center;
    }

    .calc-res-val {
      font-size: 18px;
      font-weight: 850;
      color: var(--accent-green);
      font-family: monospace;
    }
    .calc-res-val.gold { color: var(--accent-gold); }
    .calc-res-val.blue { color: var(--accent-blue); }
    .calc-res-val.red { color: var(--accent-red); }

    .calc-res-label {
      font-size: 10.5px;
      color: var(--text-muted);
      text-transform: uppercase;
      font-weight: 700;
      margin-top: 4px;
    }

    /* Pipeline Step Sequence */
    .pipeline {
      position: relative;
      padding-left: 24px;
      margin: 24px 0 40px;
    }

    .pipeline::before {
      content: '';
      position: absolute;
      left: 7px;
      top: 10px;
      bottom: 20px;
      width: 2px;
      background: linear-gradient(180deg, var(--accent-blue) 0%, var(--accent-green) 50%, var(--accent-purple) 100%);
    }

    .pipe-step {
      position: relative;
      margin-bottom: 24px;
    }
    .pipe-step:last-child {
      margin-bottom: 0;
    }

    .pipe-dot {
      position: absolute;
      left: -24px;
      top: 4px;
      width: 16px;
      height: 16px;
      border-radius: 50%;
      background: #0f172a;
      border: 3px solid var(--accent-blue);
      box-shadow: 0 0 8px var(--accent-blue);
    }
    .pipe-step:nth-child(3) .pipe-dot { border-color: var(--accent-gold); box-shadow: 0 0 8px var(--accent-gold); }
    .pipe-step:nth-child(4) .pipe-dot { border-color: var(--accent-purple); box-shadow: 0 0 8px var(--accent-purple); }
    .pipe-step:nth-child(5) .pipe-dot { border-color: var(--accent-green); box-shadow: 0 0 8px var(--accent-green); }
    .pipe-step:nth-child(6) .pipe-dot { border-color: #10b981; background: #10b981; }

    .pipe-title {
      font-size: 15px;
      font-weight: 800;
      color: #fff;
      margin-bottom: 4px;
    }

    .pipe-desc {
      font-size: 13.5px;
      color: #94a3b8;
      line-height: 1.5;
    }

    /* Action Banner */
    .action-box {
      background: linear-gradient(135deg, rgba(56, 189, 248, 0.15) 0%, rgba(16, 185, 129, 0.15) 100%);
      border: 1px solid rgba(56, 189, 248, 0.4);
      border-radius: 22px;
      padding: 30px 20px;
      text-align: center;
      margin-top: 50px;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.5);
    }

    .action-title {
      font-size: 22px;
      font-weight: 900;
      color: #fff;
      margin-bottom: 10px;
    }

    .action-desc {
      font-size: 14.5px;
      color: #cbd5e1;
      max-width: 580px;
      margin: 0 auto 22px;
      line-height: 1.55;
    }

    .telegram-btn {
      display: inline-flex;
      align-items: center;
      gap: 10px;
      background: #2563eb;
      color: #fff;
      font-weight: 800;
      font-size: 14.5px;
      padding: 14px 28px;
      border-radius: 14px;
      text-decoration: none;
      box-shadow: 0 4px 20px rgba(37, 99, 235, 0.5);
      border: none;
      cursor: pointer;
    }

    footer {
      text-align: center;
      margin-top: 60px;
      font-size: 12px;
      color: #64748b;
      line-height: 1.6;
    }
  </style>
</head>
<body>

  <div class="container">

    <!-- Sticky Nav -->
    <div class="top-nav">
      <div class="nav-brand">
        <span class="nav-dot"></span>
        QUANTARA FUND OS
      </div>
      <div class="nav-status">LIVE SYSTEM ACTIVE</div>
    </div>

    <!-- Live Market Ticker -->
    <div class="live-ticker">
      <div class="ticker-item">
        <span class="ticker-sym">BTC/USD</span>
        <span class="ticker-val">$68,420</span>
        <span class="ticker-up">+3.14%</span>
        <span class="ticker-tag">Coinbase</span>
      </div>
      <div class="ticker-item">
        <span class="ticker-sym">ETH/USD</span>
        <span class="ticker-val">$2,540</span>
        <span class="ticker-up">+1.82%</span>
        <span class="ticker-tag">Kraken</span>
      </div>
      <div class="ticker-item">
        <span class="ticker-sym">EUR/USD</span>
        <span class="ticker-val">1.0825</span>
        <span class="ticker-down">-0.12%</span>
        <span class="ticker-tag">MT5 Bridge</span>
      </div>
      <div class="ticker-item">
        <span class="ticker-sym">GOLD XAU</span>
        <span class="ticker-val">$2,738</span>
        <span class="ticker-up">+0.68%</span>
        <span class="ticker-tag">Spot Metal</span>
      </div>
      <div class="ticker-item">
        <span class="ticker-sym">NEWS SHIELD</span>
        <span class="ticker-val">NOMINAL</span>
        <span class="ticker-up">ALL GATES CLEAR</span>
      </div>
    </div>

    <!-- Hero Header -->
    <header>
      <div class="hero-badge">⚡ Autonomous Hedge-Fund Infrastructure</div>
      <h1>QUANTARA</h1>
      <p class="hero-tagline">
        An institutional-grade quantitative trading platform. Replaces an entire research and execution desk with 24/7 autonomous AI alpha discovery, mathematical truth verification, and fortress capital preservation.
      </p>
    </header>

    <!-- Key Metrics Grid -->
    <div class="stat-grid">
      <div class="stat-card">
        <div class="stat-num blue">7</div>
        <div class="stat-label">Core Subsystems</div>
      </div>
      <div class="stat-card">
        <div class="stat-num green">14</div>
        <div class="stat-label">Math Truth Gates</div>
      </div>
      <div class="stat-card">
        <div class="stat-num gold">1.0%</div>
        <div class="stat-label">Max Risk / Trade</div>
      </div>
      <div class="stat-card">
        <div class="stat-num purple">HITL</div>
        <div class="stat-label">Founder Mobile Key</div>
      </div>
    </div>

    <!-- Quick Navigation Jump Tabs -->
    <div class="filter-tabs">
      <a href="#mission" class="tab-btn active">The Mission</a>
      <a href="#subsystems" class="tab-btn">7 Subsystems</a>
      <a href="#walkthrough" class="tab-btn">Live Trade Walkthrough</a>
      <a href="#factory" class="tab-btn">Alpha Factory & AI</a>
      <a href="#truth" class="tab-btn">Truth Fortress</a>
      <a href="#risk" class="tab-btn">Risk & Trailing Stop</a>
      <a href="#telegram" class="tab-btn">Telegram Mobile Bot</a>
      <a href="#calculator" class="tab-btn">Interactive Calculator</a>
    </div>

    <!-- SECTION 1: THE MISSION -->
    <div id="mission" class="section-title">
      <span class="section-icon">🌐</span> 1. The Core Mission: An Autonomous Quant Firm
    </div>
    <p class="section-desc">Why Quantara was built and how it turns trading from gambling into institutional engineering.</p>

    <div class="card">
      <div class="card-body">
        <p>
          Traditional trading operations require 6 to 10 highly paid staff: quantitative researchers, data engineers, Python developers, risk managers, and execution traders. Despite that cost, humans are plagued by fatigue, greed, fear, and revenge-trading after losses.
        </p>
        <p>
          <b>Quantara automates the entire hedge fund workflow into software:</b>
        </p>
        <ul class="feature-list">
          <li><b>Runs 24 Hours a Day, 365 Days a Year</b>: Ingests live tick feeds across Crypto (BTC, ETH, SOL), Forex (EUR, GBP, JPY), and Metals (Gold XAU) across Tokyo, London, and New York sessions.</li>
          <li><b>Kills 99.5% of Bad Ideas Automatically</b>: The built-in mathematical engine aggressively rejects overfitted strategies before a dollar is ever placed on the table.</li>
          <li><b>Enforces Ruthless Capital Preservation</b>: Every trade has a hard stop loss with the broker, ratchets to breakeven (+1R) the moment profit is achieved, and automatically trails winning runners.</li>
          <li><b>Human-In-The-Loop Master Key</b>: The AI is physically barred from risking live money without explicit Founder approval on their personal phone via Telegram.</li>
        </ul>
      </div>
      <div class="pills-row">
        <span class="pill blue">Zero Emotional Drift</span>
        <span class="pill green">Exact Decimal Math (ADR-12)</span>
        <span class="pill gold">Physical Capital Air Gap</span>
        <span class="pill purple">Founder Telegram Governance</span>
      </div>
    </div>

    <!-- WHY BOTS FAIL VS QUANTARA -->
    <div class="compare-container">
      <div class="compare-box bad">
        <div class="compare-badge">❌ Typical Retail "Trading Bots" (The Lie)</div>
        <div class="compare-text">
          Retail bot builders take past price charts and tweak indicator settings until the backtest curve looks like a straight line to the moon. In reality, the bot merely <b>memorized historical noise</b> (curve-fitting). When connected to a live funded account, market conditions shift, and the bot blows the account in under two weeks.
        </div>
      </div>

      <div class="compare-box good">
        <div class="compare-badge">✅ Quantara Institutional Engine (The Truth)</div>
        <div class="compare-text">
          Quantara locks unseen future market data inside an <b>encrypted cryptographic enclave</b>. The strategy cannot peek at this data while optimizing. It gets <b>exactly one chance</b> on unseen data. If its edge drops or Sharpe ratio collapses, it is deleted forever. No second chances, no curve-fitting.
        </div>
      </div>
    </div>

    <!-- SECTION 2: THE 7 CORE SUBSYSTEMS -->
    <div id="subsystems" class="section-title">
      <span class="section-icon">🏛️</span> 2. In-Depth Breakdown of All 7 Subsystems
    </div>
    <p class="section-desc">The complete engineering architecture powering the platform.</p>

    <!-- Subsystem 1 -->
    <div class="card">
      <div class="card-header">
        <div class="badge-icon blue">📡</div>
        <div>
          <div class="card-title">Subsystem 1: CHRONOS Multi-Asset Data & News Defense</div>
          <div class="card-subtitle">Real-Time Ingestion, Clocks & Macro News Blackout</div>
        </div>
      </div>
      <div class="card-body">
        <p>
          CHRONOS is the sensory system. It connects to institutional exchanges and broker feeds (Coinbase, Kraken, MetaTrader 5, cTrader) with millisecond-accurate timestamping and tick normalization.
        </p>
        <p>
          <b>Economic News Blackout Firewall</b>: Spreads blow out and slippage spikes wildly during major macro news events. CHRONOS continuously reads global economic calendars and enforces an automated blackout:
        </p>
        <ul class="feature-list">
          <li><b>15 Minutes Before Event</b>: Automatically freezes all new order placement.</li>
          <li><b>During Event</b>: Protects existing positions and monitors volatility spikes.</li>
          <li><b>30 Minutes After Event</b>: Waits until liquidity pools stabilize and spreads normalize before resuming trade discovery.</li>
          <li><b>Covered News Catalysts</b>: CPI (Inflation), Non-Farm Payrolls (NFP), FOMC Interest Rate Decisions, GDP, and central bank speeches.</li>
        </ul>
      </div>
      <div class="pills-row">
        <span class="pill blue">Coinbase & Kraken Live Ticks</span>
        <span class="pill blue">MT5 Headless Bridge</span>
        <span class="pill green">CPI / NFP News Shield</span>
        <span class="pill gold">Zero Lookahead Invariant</span>
      </div>
    </div>

    <!-- Subsystem 2 -->
    <div class="card">
      <div class="card-header">
        <div class="badge-icon purple">🧠</div>
        <div>
          <div class="card-title">Subsystem 2: Institutional Strategy Archetypes</div>
          <div class="card-subtitle">7 Algorithmic Playbooks Designed for Modern Markets</div>
        </div>
      </div>
      <div class="card-body">
        <p>
          Rather than relying on primitive single-indicator indicators, Quantara codifies institutional market microstructure, Smart Money Concepts (SMC), and volatility dynamics into 7 modular strategy families:
        </p>
        <div class="archetype-grid">
          <div class="archetype-item">
            <div class="arch-name">🎯 1. ICT 2022 Mentorship Model</div>
            <div class="arch-desc">Identifies Asian session liquidity sweeps, confirms a Market Structure Shift (MSS) with energetic displacement, and enters on Fair Value Gap (FVG) retests.</div>
          </div>
          <div class="archetype-item">
            <div class="arch-name">⚡ 2. ICT Silver Bullet</div>
            <div class="arch-desc">Precision time-window execution strictly between 10:00 AM - 11:00 AM New York time and London open, hunting institutional liquidity pools.</div>
          </div>
          <div class="archetype-item">
            <div class="arch-name">📦 3. ICT Order Block Mitigation</div>
            <div class="arch-desc">Locates the exact footprint candles where institutional institutions placed large orders and enters when price returns to mitigate the block.</div>
          </div>
          <div class="archetype-item">
            <div class="arch-name">📈 4. EMA Multi-Timeframe Trend</div>
            <div class="arch-desc">Aligns 20, 50, and 200 EMAs across higher timeframes to ride explosive momentum moves while filtering out low-volume consolidation chop.</div>
          </div>
          <div class="archetype-item">
            <div class="arch-name">🏔️ 5. Donchian Volatility Breakouts</div>
            <div class="arch-desc">Modernized Turtle Trading system that catches multi-week channel breakouts with volatility-scaled position sizing and trailing stops.</div>
          </div>
          <div class="archetype-item">
            <div class="arch-name">🔄 6. Bollinger Band & RSI Reversion</div>
            <div class="arch-desc">Exploits extreme statistical deviations (2.5+ standard deviations) during sideways, range-bound regimes for rapid mean-reversion profits.</div>
          </div>
          <div class="archetype-item">
            <div class="arch-name">🌊 7. Session Momentum Expansion</div>
            <div class="arch-desc">Capitalizes on explosive volume surges during the London/New York session overlap, taking directional breakouts with tight risk.</div>
          </div>
        </div>
      </div>
      <div class="pills-row">
        <span class="pill purple">Liquidity Sweeps</span>
        <span class="pill purple">Fair Value Gaps (FVG)</span>
        <span class="pill purple">Order Blocks (OB)</span>
        <span class="pill purple">Trend & Mean Reversion</span>
      </div>
    </div>

    <!-- Subsystem 3 -->
    <div id="factory" class="card">
      <div class="card-header">
        <div class="badge-icon gold">⚡</div>
        <div>
          <div class="card-title">Subsystem 3: 24/7 Autonomous Cloud Alpha Factory</div>
          <div class="card-subtitle">Dedicated Cloud Research Node (203.0.113.20)</div>
        </div>
      </div>
      <div class="card-body">
        <p>
          Quantara runs a dedicated cloud research server in Google Cloud (<code>quantara-alpha-factory-01</code>) that operates unattended around the clock. It features a coordinated team of specialized AI agents:
        </p>
        <ul class="feature-list">
          <li><b>PROMETHEUS (Idea Inception Agent)</b>: Analyzes macro regime changes, volatility spikes, and order flow to hypothesize new trading edges.</li>
          <li><b>FORGE (Strict Compiler Agent)</b>: Converts English ideas into mathematical JSON contracts (<code>strategy-spec/2</code>). <b>Crucial safety</b>: The AI is physically prohibited from writing raw Python scripts, eliminating hallucinated code bugs entirely.</li>
          <li><b>SENTINEL (Quantitative Stress-Tester)</b>: Executes exhaustive Walk-Forward sweeps across historical bull, bear, and consolidation markets.</li>
          <li><b>JUDGE (Cryptographic Enclave Auditor)</b>: Enforces single-shot holdout tests and verifies cryptographic signatures before any strategy is eligible for review.</li>
          <li><b>ATLAS (Chief Architect Agent)</b>: Oversees system integrity, risk limits, and code health.</li>
        </ul>
        <p style="margin-top: 12px;">
          <b>Hard Hardware Safeguards</b>: The worker daemon is protected by a 2GB RAM watchdog (preventing memory leaks), a 60-second task timeout firewall, and runs under an autonomous Linux <code>systemd</code> service.
        </p>
      </div>
      <div class="pills-row">
        <span class="pill gold">Cloud Node: 203.0.113.20</span>
        <span class="pill gold">2GB RAM Memory Watchdog</span>
        <span class="pill gold">Autonomous 24/7 Daemon</span>
        <span class="pill green">Zero Broker Credentials</span>
      </div>
    </div>

    <!-- Subsystem 4 -->
    <div id="truth" class="card">
      <div class="card-header">
        <div class="badge-icon green">📐</div>
        <div>
          <div class="card-title">Subsystem 4: Mathematical Truth Fortress</div>
          <div class="card-subtitle">Severe Statistical Penalties Eliminating Curve-Fitting & Luck</div>
        </div>
      </div>
      <div class="card-body">
        <p>
          If you test 1,000 bad trading strategies on historical data, purely by luck, a few will show high profits. Amateur traders fall into this trap. Quantara eliminates it using institutional statistical mathematics:
        </p>
        <ul class="feature-list">
          <li><b>Walk-Forward Optimization (WFO)</b>: Splits historical data into rolling train and test windows. Parameters are trained on past data and evaluated on subsequent unseen periods.</li>
          <li><b>Multiplicity Ledger ($N_{\text{space}}$)</b>: The system logs every single parameter combination ever tested. As attempts increase, the required mathematical hurdle automatically rises.</li>
          <li><b>Bailey Deflated Sharpe Ratio (DSR)</b>: Quantifies the probability that a strategy's returns are a genuine structural edge rather than a statistical fluke.</li>
          <li><b>Probability of Backtest Overfitting (PBO)</b>: Uses Combinatorial Symmetric Cross-Validation (CSCV) to mathematically guarantee PBO is below 10%.</li>
          <li><b>1,000 Synthetic Placebo Tests</b>: Shuffles market candles and injects synthetic noise. If a strategy produces profits on random noise, it is immediately discarded.</li>
          <li><b>Walk-Forward Efficiency (WFE)</b>: Requires the strategy's out-of-sample performance to retain at least 50% to 60% of its in-sample performance.</li>
        </ul>
      </div>
      <div class="pills-row">
        <span class="pill green">Bailey DSR</span>
        <span class="pill green">PBO & CSCV Analysis</span>
        <span class="pill green">1,000 Placebo Trials</span>
        <span class="pill blue">Exact Decimal Math (ADR-12)</span>
      </div>
    </div>

    <!-- Subsystem 5 -->
    <div class="card">
      <div class="card-header">
        <div class="badge-icon blue">🔒</div>
        <div>
          <div class="card-title">Subsystem 5: Cryptographic Holdout Enclave</div>
          <div class="card-subtitle">The Ultimate Lie Detector: Single-Shot Ticket Burning</div>
        </div>
      </div>
      <div class="card-body">
        <p>
          The most critical innovation in Quantara: <b>Future market data is physically locked in an encrypted vault</b> with Ed25519 digital keys.
        </p>
        <ul class="feature-list">
          <li><b>Zero Data Peeking</b>: Strategies are tuned only on in-sample and validation data. They have zero access to the holdout enclave during research.</li>
          <li><b>Burn-on-Read Policy</b>: To test against holdout data, a strategy must burn its cryptographic ticket. It gets <b>one single run</b>.</li>
          <li><b>Immediate Elimination</b>: If performance degrades on the holdout partition, the candidate is marked <code>FAILED</code> and permanently purged. It cannot be re-tuned on that data.</li>
        </ul>
      </div>
      <div class="pills-row">
        <span class="pill blue">Ed25519 Cryptographic Signatures</span>
        <span class="pill blue">Single-Shot Burn-on-Read</span>
        <span class="pill red">Zero Parameter Re-tuning</span>
        <span class="pill green">Absolute Unseen Proof</span>
      </div>
    </div>

    <!-- Subsystem 6 -->
    <div id="risk" class="card">
      <div class="card-header">
        <div class="badge-icon red">🏰</div>
        <div>
          <div class="card-title">Subsystem 6: FORTRESS Capital Protection & Trailing Stops</div>
          <div class="card-subtitle">Live Risk Management, Breakeven Ratchets & Circuit Breakers</div>
        </div>
      </div>
      <div class="card-body">
        <p>
          Making profit is secondary; preserving capital is paramount. Every trade submitted by Quantara is strictly bound by mechanical risk invariants:
        </p>
        <div class="risk-box">
          <div class="risk-box-header">🛡️ The 4-Tier Protection Protocol</div>
          <div class="risk-rule">
            <span class="rule-tag red">Entry</span>
            <div class="rule-body"><b>Hard Protective Stop</b>: Placed on broker servers at order entry. Fixed risk of 1.0% maximum. Position size auto-scales with volatility (ATR).</div>
          </div>
          <div class="risk-rule">
            <span class="rule-tag gold">+1R Profit</span>
            <div class="rule-body"><b>Automatic Breakeven Ratchet</b>: The second the trade gains +1.0R in profit, the stop instantly snaps to entry price. The trade becomes 100% risk-free.</div>
          </div>
          <div class="risk-rule">
            <span class="rule-tag green">Runners</span>
            <div class="rule-body"><b>Monotonic ATR Trailing Stop</b>: Dynamic runner trailing stop that trails from highest high. It only tightens to lock in accrued profit and physically never retreats.</div>
          </div>
          <div class="risk-rule">
            <span class="rule-tag blue">Drift</span>
            <div class="rule-body"><b>ADR-27 Real-Time Drift Halt</b>: If live execution tracking decays >2.5σ from simulated models or encounters a 6% drawdown, all trading halts instantly.</div>
          </div>
        </div>
      </div>
      <div class="pills-row">
        <span class="pill red">1.0% Hard Max Risk</span>
        <span class="pill gold">Breakeven at +1R</span>
        <span class="pill green">Monotonic ATR Trailing</span>
        <span class="pill red">Daily & Global Circuit Breakers</span>
      </div>
    </div>

    <!-- Subsystem 7 -->
    <div class="card">
      <div class="card-header">
        <div class="badge-icon green">⚡</div>
        <div>
          <div class="card-title">Subsystem 7: Dual-Node Cloud Hardware Architecture</div>
          <div class="card-subtitle">Physical Air Gap Between Research and Real Capital</div>
        </div>
      </div>
      <div class="card-body">
        <p>
          Quantara separates research from money across two completely isolated cloud servers:
        </p>
        <ul class="feature-list">
          <li><b>Node 1: Research Alpha Factory (<code>203.0.113.20</code>)</b>: Dedicated 4 vCPU, 16GB Google Cloud node. Runs 24/7 AI discovery and math tests. Holds <b>zero broker logins, zero MT5 passwords, and zero trade tokens</b>. Its network firewall blocks broker ports 8001, 5035, and 5036.</li>
          <li><b>Node 2: Live Execution Gateway (<code>203.0.113.10</code>)</b>: Dedicated execution server with live MetaTrader 5 Wine bridge. Strictly locked behind Fortress firewalls and accessible only via Founder Telegram ID.</li>
        </ul>
        <p style="margin-top: 10px;">
          <b>Security Invariant</b>: Even if the research server is compromised, it is <b>physically impossible</b> for anyone to access, trade, or withdraw capital.
        </p>
      </div>
      <div class="pills-row">
        <span class="pill green">Research Node: 203.0.113.20</span>
        <span class="pill green">Live Node: 203.0.113.10</span>
        <span class="pill gold">Physical Network Air Gap</span>
        <span class="pill purple">Zero Broker Secrets on Worker</span>
      </div>
    </div>

    <!-- SECTION 3: VISUAL TRADE WALKTHROUGH -->
    <div id="walkthrough" class="section-title">
      <span class="section-icon">📈</span> 3. Anatomy of a Winning Trade (Step-by-Step)
    </div>
    <p class="section-desc">How a real ICT Fair Value Gap trade unfolds with Fortress protection.</p>

    <div class="trade-visual-card">
      <div class="card-title" style="font-size: 18px;">BTC/USD Long Execution • London/NY Session</div>
      <div class="card-subtitle">Initial Account Balance: $100,000 • Risk: 1.0% ($1,000)</div>

      <div class="trade-steps-flow">
        <div class="trade-step-item">
          <div class="t-step-num">1</div>
          <div class="t-step-content">
            <div class="t-step-title">
              <span>Asian Session Liquidity Sweep</span>
              <span class="t-step-tag" style="background: rgba(56, 189, 248, 0.15); color: var(--accent-blue);">09:30 AM NY</span>
            </div>
            <div class="t-step-desc">
              Price dips sharply below the Asian session low ($66,950), triggering retail stop losses and accumulating institutional buy liquidity.
            </div>
          </div>
        </div>

        <div class="trade-step-item">
          <div class="t-step-num">2</div>
          <div class="t-step-content">
            <div class="t-step-title">
              <span>Displacement & Fair Value Gap (FVG)</span>
              <span class="t-step-tag" style="background: rgba(168, 85, 247, 0.15); color: var(--accent-purple);">09:45 AM NY</span>
            </div>
            <div class="t-step-desc">
              Violent bullish green candle displaces price up to $67,500, creating a clean 15-minute Fair Value Gap between $67,150 and $67,250.
            </div>
          </div>
        </div>

        <div class="trade-step-item">
          <div class="t-step-num">3</div>
          <div class="t-step-content">
            <div class="t-step-title">
              <span>Limit Order Entry & Hard Stop Placed</span>
              <span class="t-step-tag" style="background: rgba(245, 158, 11, 0.15); color: var(--accent-gold);">10:05 AM NY</span>
            </div>
            <div class="t-step-desc">
              Price retraces into the FVG. Quantara fills Long at <b>$67,200</b>. Hard broker stop placed at <b>$66,800</b> ($400 stop distance). Position sized to exactly $1,000 risk (2.5 BTC).
            </div>
          </div>
        </div>

        <div class="trade-step-item">
          <div class="t-step-num">4</div>
          <div class="t-step-content">
            <div class="t-step-title">
              <span>+1.0R Reached: Stop Ratchets to Breakeven</span>
              <span class="t-step-tag" style="background: rgba(16, 185, 129, 0.15); color: var(--accent-green);">10:25 AM NY</span>
            </div>
            <div class="t-step-desc">
              Price reaches <b>$67,600</b> (+1.0R gain = +$1,000 open profit). Fortress immediately modifies the broker stop to <b>$67,200 (Breakeven + fee buffer)</b>. <b>The trade is now 100% RISK-FREE.</b>
            </div>
          </div>
        </div>

        <div class="trade-step-item">
          <div class="t-step-num">5</div>
          <div class="t-step-content">
            <div class="t-step-title">
              <span>Monotonic Trailing Stop Locks Profits</span>
              <span class="t-step-tag" style="background: rgba(16, 185, 129, 0.15); color: var(--accent-green);">11:15 AM NY</span>
            </div>
            <div class="t-step-desc">
              Price surges past $68,200 (+2.5R) and reaches a high of $68,600 (+3.5R). Trailing stop automatically ratchets bar-by-bar behind ATR swing lows, locking in profits at $68,300 (+2.75R). Stop physically never retreats.
            </div>
          </div>
        </div>

        <div class="trade-step-item">
          <div class="t-step-num">6</div>
          <div class="t-step-content">
            <div class="t-step-title">
              <span>Exit Executed: +$3,400 Net Profit (+3.4R)</span>
              <span class="t-step-tag" style="background: rgba(16, 185, 129, 0.25); color: #fff;">11:45 AM NY</span>
            </div>
            <div class="t-step-desc">
              Price retraces and hits trailing stop at $68,560. Position closes cleanly. Total return: <b>+$3,400 (+3.4% on account)</b> with zero drawdown tolerated once in profit.
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- SECTION 4: FOUNDER MOBILE COMMAND CENTER (TELEGRAM HITL) -->
    <div id="telegram" class="section-title">
      <span class="section-icon">📱</span> 4. Founder Mobile Command Center (Telegram HITL)
    </div>
    <p class="section-desc">You are always in control. Real-time alerts, strategy dossiers, and emergency killswitches on your phone.</p>

    <div class="tg-chat-frame">
      <div class="tg-header">
        <div class="tg-bot-info">
          <div class="tg-bot-avatar">🤖</div>
          <div>
            <div class="tg-bot-name">Quantara-2 (@quantara2_bot)</div>
            <div class="tg-bot-status">● Institutional Gateway Active</div>
          </div>
        </div>
        <div style="font-size: 11px; color: #94a3b8; font-weight: 700;">FOUNDER RBAC ID: 100000000</div>
      </div>

      <div class="tg-body">
        <!-- Bot Alert -->
        <div class="tg-bubble bot">
          <b>🎯 NEW ALPHA CANDIDATE VALIDATED</b><br>
          <b>Node</b>: <code>quantara-alpha-factory-01</code><br>
          <b>Strategy Key</b>: <code>ict_silver_bullet_btc_15m</code><br>
          <b>Archetype</b>: ICT NY Killzone Imbalance<br>
          <br>
          📊 <b>Validation Metrics</b>:<br>
          • WFO Mean Test Sharpe: <b>2.18</b><br>
          • Holdout OOS Sharpe: <b>1.94</b><br>
          • Walk-Forward Efficiency: <b>89.0%</b><br>
          • Holdout Trades: <b>142</b><br>
          • Max Historical Drawdown: <b>4.8%</b><br>
          • Expectancy: <b>$245.50 / trade</b><br>
          <br>
          🔒 <b>State</b>: <code>OOS_VALIDATED</code> (Zero Auto-Enrollment)<br>
          <br>
          👉 <b>Founder HITL Review</b>:
          <div class="tg-action-btn-row">
            <span class="tg-action-btn">/review_strategy</span>
            <span class="tg-action-btn" style="background: rgba(16, 185, 129, 0.2); color: var(--accent-green); border-color: rgba(16, 185, 129, 0.4);">/enroll</span>
            <span class="tg-action-btn" style="background: rgba(239, 68, 68, 0.15); color: var(--accent-red); border-color: rgba(239, 68, 68, 0.3);">/reject</span>
          </div>
          <div class="tg-time">10:42 AM</div>
        </div>

        <!-- Founder Reply -->
        <div class="tg-bubble user">
          /enroll ict_silver_bullet_btc_15m
          <div class="tg-time">10:43 AM</div>
        </div>

        <!-- Bot Confirmation -->
        <div class="tg-bubble bot">
          ✅ <b>STRATEGY ENROLLED IN 30-DAY SOAK TEST</b><br>
          Candidate <code>ict_silver_bullet_btc_15m</code> promoted to Forward Incubation.<br>
          • Execution Mode: Paper Live Feed<br>
          • Soak Duration: 30 Consecutive Days Required<br>
          • Drift Monitoring: Active (ADR-27 Sentinel)<br>
          <div class="tg-time">10:43 AM</div>
        </div>

        <!-- Founder Status Query -->
        <div class="tg-bubble user">
          /status
          <div class="tg-time">11:15 AM</div>
        </div>

        <!-- Bot Status Reply -->
        <div class="tg-bubble bot">
          🏛️ <b>QUANTARA FUND OS STATUS</b><br>
          • <b>Account Balance</b>: $104,250.00 (+4.25%)<br>
          • <b>Daily PnL</b>: +$1,420.00 (1 Open Trade)<br>
          • <b>Active Position</b>: BTC/USD Long (Stop at Breakeven)<br>
          • <b>Alpha Factory Node</b>: Running 24/7 (203.0.113.20)<br>
          • <b>Live Gateway Node</b>: 203.0.113.10 (Uptime: 33h 24m)<br>
          • <b>Memory Watchdog</b>: 60.7MB / 2048MB<br>
          <div class="tg-time">11:15 AM</div>
        </div>
      </div>
    </div>

    <!-- SECTION 5: COMPLETE 6-STAGE STRATEGY LIFECYCLE -->
    <div class="section-title">
      <span class="section-icon">🚀</span> 5. Complete 6-Stage Strategy Lifecycle
    </div>
    <p class="section-desc">How a trading hypothesis evolves from pure mathematical code into live capital execution.</p>

    <div class="pipeline">
      <div class="pipe-step">
        <div class="pipe-dot"></div>
        <div class="pipe-title">Stage 1: Autonomous AI Discovery & Formulation</div>
        <div class="pipe-desc">PROMETHEUS & FORGE synthesize an economic edge (e.g. Asian liquidity sweep on Bitcoin). Compiled into strict JSON DSL data with zero loose Python scripts.</div>
      </div>
      <div class="pipe-step">
        <div class="pipe-dot"></div>
        <div class="pipe-title">Stage 2: Walk-Forward Parameter Matrix Optimization</div>
        <div class="pipe-desc">SENTINEL sweeps parameters across rolling train/test splits covering bull, bear, and chop regimes to verify the edge is robust, not curve-fitted.</div>
      </div>
      <div class="pipe-step">
        <div class="pipe-dot"></div>
        <div class="pipe-title">Stage 3: Cryptographic Holdout Enclave (Single-Shot)</div>
        <div class="pipe-desc">JUDGE unlocks the encrypted out-of-sample data vault. Burns the single-shot ticket. If returns collapse on unseen data, strategy is deleted immediately.</div>
      </div>
      <div class="pipe-step">
        <div class="pipe-dot"></div>
        <div class="pipe-title">Stage 4: Founder Mobile Review & Enrollment (HITL)</div>
        <div class="pipe-desc">A detailed performance dossier arrives at <code>@quantara2_bot</code>. You review Sharpe, drawdown, and win-rate on your phone, then tap <code>/enroll</code>.</div>
      </div>
      <div class="pipe-step">
        <div class="pipe-dot"></div>
        <div class="pipe-title">Stage 5: 30-Day Forward Soak Incubation</div>
        <div class="pipe-desc">Strategy must trade live real-time tick feeds for 30 consecutive days without human intervention, maintaining zero reconciliation errors and zero drift halts.</div>
      </div>
      <div class="pipe-step">
        <div class="pipe-dot"></div>
        <div class="pipe-title">Stage 6: Scaled Institutional Capital Allocation</div>
        <div class="pipe-desc">Strategy graduates to live real money on MetaTrader 5 or cTrader with hard broker stop losses, +1R breakeven ratchets, and monotonic trailing exits active.</div>
      </div>
    </div>

    <!-- SECTION 6: COMPARISON MATRIX -->
    <div class="section-title">
      <span class="section-icon">⚖️</span> 6. Retail Bot vs Quantara Institutional OS
    </div>
    <p class="section-desc">A side-by-side comparison across every critical trading dimension.</p>

    <div class="table-wrapper">
      <table class="quant-table">
        <thead>
          <tr>
            <th>Dimension</th>
            <th>Retail "Trading Bots"</th>
            <th>Quantara Institutional OS</th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <td><b>Edge Discovery</b></td>
            <td>Manual indicator tweaking on TradingView until chart looks good.</td>
            <td><span class="table-check">✓</span> Autonomous 24/7 AI Alpha Factory testing thousands of hypotheses.</td>
          </tr>
          <tr>
            <td><b>Curve-Fitting Check</b></td>
            <td><span class="table-cross">✗</span> None. Highly overfitted to historical noise.</td>
            <td><span class="table-check">✓</span> Bailey Deflated Sharpe (DSR), PBO, and 1,000 synthetic placebo stress tests.</td>
          </tr>
          <tr>
            <td><b>Unseen Future Data</b></td>
            <td><span class="table-cross">✗</span> Zero protection; creator looks at future data while tweaking.</td>
            <td><span class="table-check">✓</span> Cryptographic Holdout Enclave with Ed25519 single-shot burn-on-read.</td>
          </tr>
          <tr>
            <td><b>Risk Management</b></td>
            <td><span class="table-cross">✗</span> Martingale, grid averaging down, or arbitrary loose stops.</td>
            <td><span class="table-check">✓</span> Fixed 1.0% risk per trade, hard broker-side stop loss at entry.</td>
          </tr>
          <tr>
            <td><b>Profit Ratchet</b></td>
            <td><span class="table-cross">✗</span> Fixed take-profit target that often reverses into a loss.</td>
            <td><span class="table-check">✓</span> Automatic Breakeven at +1R profit, monotonic trailing stop on runners.</td>
          </tr>
          <tr>
            <td><b>Execution Safety</b></td>
            <td>Single PC/laptop, vulnerable to internet crashes and freezes.</td>
            <td><span class="table-check">✓</span> Dual-node air-gapped Google Cloud cluster with 24/7 systemd monitoring.</td>
          </tr>
          <tr>
            <td><b>Emergency Control</b></td>
            <td>Manual panic button; user must log into desktop terminal.</td>
            <td><span class="table-check">✓</span> Instant mobile Telegram commands (<code>/halt</code>, <code>/kill</code>, <code>/status</code>).</td>
          </tr>
        </tbody>
      </table>
    </div>

    <!-- SECTION 7: INTERACTIVE RISK & PROFIT CALCULATOR -->
    <div id="calculator" class="calc-card">
      <div class="calc-header">
        <span>🧮</span> Interactive Fortress Risk & Return Calculator
      </div>
      <p style="font-size: 13.5px; color: #94a3b8; margin-bottom: 18px;">
        Test how Quantara's exact mathematical risk-sizing and +1R breakeven ratchet protect your capital on any account balance.
      </p>

      <div class="calc-row">
        <div class="calc-label">Account Capital ($ USD):</div>
        <input type="number" id="calc-balance" class="calc-input" value="100000" step="5000" min="1000">
      </div>

      <div class="calc-row">
        <div class="calc-label">Risk Per Trade (%):</div>
        <select id="calc-risk" class="calc-select">
          <option value="0.5">Conservative (0.5%)</option>
          <option value="1.0" selected>Standard Quantara (1.0%)</option>
          <option value="1.5">Aggressive (1.5%)</option>
        </select>
      </div>

      <div class="calc-results-grid">
        <div class="calc-res-item">
          <div id="res-risk" class="calc-res-val red">$1,000</div>
          <div class="calc-res-label">Max Risk Per Trade</div>
        </div>
        <div class="calc-res-item">
          <div id="res-be" class="calc-res-val gold">+$1,000 (+1R)</div>
          <div class="calc-res-label">Breakeven Trigger (Risk Free)</div>
        </div>
        <div class="calc-res-item">
          <div id="res-r2" class="calc-res-val blue">+$2,000 (+2R)</div>
          <div class="calc-res-label">Target 1 Profit</div>
        </div>
        <div class="calc-res-item">
          <div id="res-r3" class="calc-res-val">+$3,500 (+3.5R)</div>
          <div class="calc-res-label">Runner Trailing Target</div>
        </div>
      </div>
    </div>

    <!-- FINAL CALLOUT BANNER -->
    <div class="action-box">
      <div class="action-title">The Power of an Institutional Fund in Your Pocket</div>
      <div class="action-desc">
        Quantara combines multi-asset institutional market feeds, autonomous AI hypothesis creation, mathematical anti-overfitting enclaves, and live fortress risk management—all controlled from your personal phone.
      </div>
      <button class="telegram-btn" onclick="alert('Connected to Quantara Fund OS via Telegram Bot @quantara2_bot')">
        📱 Dedicated Bot: @quantara2_bot Connected
      </button>
    </div>

    <!-- Footer -->
    <footer>
      QUANTARA Quantitative Fund OS • Institutional Architecture v2.5<br>
      Autonomous Alpha Discovery • Cryptographic Truth Enclaves • Fortress Execution<br>
      Dual Cloud Infrastructure: 203.0.113.20 (Research) • 203.0.113.10 (Gateway)
    </footer>

  </div>

  <script>
    // Interactive Calculator Logic
    function updateCalc() {
      const balance = parseFloat(document.getElementById('calc-balance').value) || 0;
      const riskPct = parseFloat(document.getElementById('calc-risk').value) || 1.0;
      
      const maxRisk = balance * (riskPct / 100);
      const beGain = maxRisk;
      const r2Gain = maxRisk * 2;
      const r3Gain = maxRisk * 3.5;

      document.getElementById('res-risk').textContent = '$' + maxRisk.toLocaleString(undefined, {minimumFractionDigits: 0, maximumFractionDigits: 2});
      document.getElementById('res-be').textContent = '+$' + beGain.toLocaleString(undefined, {minimumFractionDigits: 0, maximumFractionDigits: 2}) + ' (+1R)';
      document.getElementById('res-r2').textContent = '+$' + r2Gain.toLocaleString(undefined, {minimumFractionDigits: 0, maximumFractionDigits: 2}) + ' (+2R)';
      document.getElementById('res-r3').textContent = '+$' + r3Gain.toLocaleString(undefined, {minimumFractionDigits: 0, maximumFractionDigits: 2}) + ' (+3.5R)';
    }

    document.getElementById('calc-balance').addEventListener('input', updateCalc);
    document.getElementById('calc-risk').addEventListener('change', updateCalc);
    updateCalc();

    // Tab button highlight
    const tabBtns = document.querySelectorAll('.tab-btn');
    tabBtns.forEach(btn => {
      btn.addEventListener('click', function() {
        tabBtns.forEach(b => b.classList.remove('active'));
        this.classList.add('active');
      });
    });
  </script>

</body>
</html>
"""

research_host = os.getenv("QUANTARA_RESEARCH_HOST", "203.0.113.20")
gateway_host = os.getenv("QUANTARA_GATEWAY_HOST", "203.0.113.11")
html_content = html_content.replace("203.0.113.20", research_host).replace("203.0.113.10", gateway_host)

with open("/opt/quantara/quantara_overview.html", "w") as f:
    f.write(html_content)

print(f"Generated quantara_overview.html successfully, length: {len(html_content)} bytes")

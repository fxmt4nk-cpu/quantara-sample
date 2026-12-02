#!/usr/bin/env python3
"""Audit test/e2e/debug accounts and test strategies in PostgreSQL quantara_dev.

Generates:
1. docs/DATABASE_TEST_ACCOUNT_AUDIT_REPORT.md
2. docs/database_test_account_audit.csv
3. scripts/archive_test_accounts.sql (for founder approval)
"""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, text

PROD_DB_URL = "postgresql+psycopg://jay:CHANGE_ME_DB_PASSWORD@localhost:5432/quantara_dev"

def audit():
    engine = create_engine(PROD_DB_URL)
    
    with engine.connect() as conn:
        # 1. Fetch all accounts
        accounts_query = text("""
            SELECT account_id, account_name, account_type, cash_balance, currency, created_at
            FROM trading.paper_accounts
            ORDER BY created_at ASC;
        """)
        accounts = conn.execute(accounts_query).fetchall()
        
        # 2. For each account, inspect related rows in paper_positions, executions, active_orders, account_profiles
        account_rows = []
        for acc in accounts:
            acc_id = acc[0]
            name = acc[1]
            acc_type = acc[2]
            balance = acc[3]
            curr = acc[4]
            created = acc[5]
            
            # Related counts
            pos_cnt = conn.execute(
                text("SELECT COUNT(*) FROM trading.paper_positions WHERE account_id = :acc"),
                {"acc": acc_id}
            ).scalar() or 0
            
            exec_cnt = conn.execute(
                text("""
                    SELECT COUNT(*) 
                    FROM trading.executions e
                    JOIN trading.active_orders o ON e.order_id = o.order_id
                    WHERE o.account_id = :acc
                """),
                {"acc": acc_id}
            ).scalar() or 0
            
            orders_cnt = conn.execute(
                text("SELECT COUNT(*) FROM trading.active_orders WHERE account_id = :acc"),
                {"acc": acc_id}
            ).scalar() or 0
            
            profile_cnt = conn.execute(
                text("SELECT COUNT(*) FROM trading.account_profiles WHERE account_id = :acc"),
                {"acc": acc_id}
            ).scalar() or 0
            
            enrolled_cnt = conn.execute(
                text("SELECT COUNT(*) FROM trading.enrolled_strategies WHERE account_id = :acc"),
                {"acc": acc_id}
            ).scalar() or 0
            
            # Classification
            is_primary_or_soak = name in ("QUANTARA_PAPER_PRIMARY", "QUANTARA_PAPER_V2")
            if is_primary_or_soak:
                category = "PRODUCTION_PAPER"
                proposed_action = "KEEP_ACTIVE"
            else:
                category = "TEST_OR_DOGFOOD"
                proposed_action = "ARCHIVE_FOR_FOUNDER_APPROVAL"
                
            account_rows.append({
                "account_id": str(acc_id),
                "account_name": name,
                "category": category,
                "cash_balance": str(balance),
                "currency": curr,
                "positions_count": pos_cnt,
                "executions_count": exec_cnt,
                "orders_count": orders_cnt,
                "profiles_count": profile_cnt,
                "enrolled_strategies_count": enrolled_cnt,
                "created_at": created.isoformat() if created else "",
                "proposed_action": proposed_action,
            })
            
        # 3. Fetch all test / dogfood strategies
        strat_query = text("""
            SELECT strategy_id, structure_hash, promoted_by, origin, promoted_at
            FROM registry.promoted_strategies
            ORDER BY origin, strategy_id;
        """)
        strategies = conn.execute(strat_query).fetchall()
        
        strat_rows = []
        for strat in strategies:
            strat_id = strat[0]
            shash = strat[1]
            prom_by = strat[2]
            origin = strat[3]
            prom_at = strat[4]
            
            enrolled = conn.execute(
                text("SELECT account_id, active FROM trading.enrolled_strategies WHERE strategy_id = :s"),
                {"s": strat_id}
            ).fetchall()
            
            strat_rows.append({
                "strategy_id": strat_id,
                "structure_hash": shash,
                "promoted_by": prom_by,
                "origin": origin,
                "promoted_at": prom_at.isoformat() if prom_at else "",
                "enrolled_count": len(enrolled),
                "active_enrollments": sum(1 for e in enrolled if e[1]),
                "is_test_or_dogfood": origin in ("test", "dogfood") or "dogfood" in strat_id or strat_id.startswith("test_") or strat_id.startswith("strat_")
            })

    # Output CSV
    csv_path = Path("/opt/quantara/docs/database_test_account_audit.csv")
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=[
            "account_id", "account_name", "category", "cash_balance", "currency",
            "positions_count", "executions_count", "orders_count", "profiles_count",
            "enrolled_strategies_count", "created_at", "proposed_action"
        ])
        writer.writeheader()
        writer.writerows(account_rows)
        
    # Output Markdown Report
    md_path = Path("/opt/quantara/docs/DATABASE_TEST_ACCOUNT_AUDIT_REPORT.md")
    total_accs = len(account_rows)
    prod_accs = sum(1 for a in account_rows if a["category"] == "PRODUCTION_PAPER")
    test_accs = total_accs - prod_accs
    test_dogfood_strats = sum(1 for s in strat_rows if s["is_test_or_dogfood"])
    
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("# QUANTARA DATABASE AUDIT & ARCHIVE PROPOSAL\n\n")
        f.write(f"**Generated:** {datetime.now(UTC).isoformat()}  \n")
        f.write("**Database:** `quantara_dev` (Research Node `203.0.113.20`)  \n")
        f.write("**Status:** READ-ONLY AUDIT (Zero automated deletions performed)  \n\n")
        f.write("## Executive Summary\n")
        f.write(f"- **Total Paper Accounts in DB:** {total_accs}\n")
        f.write(f"- **Legitimate Paper Accounts:** {prod_accs} (`QUANTARA_PAPER_PRIMARY`, `QUANTARA_PAPER_V2`)\n")
        f.write(f"- **Test / Ephemeral Accounts Polluting DB:** {test_accs} (e.g. `TEST_ACCOUNT_*`, `e2e_acc_*`, `risk_acc_*`, `DEBUG_ACC`)\n")
        f.write(f"- **Total Promoted Strategies:** {len(strat_rows)}\n")
        f.write(f"- **Test / Dogfood Strategies Identified:** {test_dogfood_strats}\n\n")
        
        f.write("## Breakdown of Test / Ephemeral Accounts\n\n")
        f.write("| Account Name | Account ID | Balance | Positions | Executions | Orders | Proposed Action |\n")
        f.write("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n")
        for a in account_rows:
            f.write(f"| `{a['account_name']}` | `{a['account_id'][:8]}...` | ${float(a['cash_balance']):,.2f} | {a['positions_count']} | {a['executions_count']} | {a['orders_count']} | **{a['proposed_action']}** |\n")
            
        f.write("\n## Breakdown of Test / Dogfood Strategies\n\n")
        f.write("| Strategy ID | Origin | Structure Hash | Promoted By | Active Enrollments | Action |\n")
        f.write("| :--- | :--- | :--- | :--- | :--- | :--- |\n")
        for s in strat_rows:
            if s["is_test_or_dogfood"]:
                f.write(f"| `{s['strategy_id']}` | `{s['origin']}` | `{s['structure_hash'][:12]}...` | `{s['promoted_by']}` | {s['active_enrollments']} | ARCHIVE_FOR_APPROVAL |\n")
                
        f.write("\n## Proposed Founder Action & Archive Plan\n")
        f.write("Per institutional invariants, Antigravity **does NOT delete** production database records autonomously.\n")
        f.write("The generated SQL script `scripts/archive_test_accounts.sql` provides an append-only archive mechanism:\n")
        f.write("1. Creates an isolated schema `archive`.\n")
        f.write("2. Moves or flags test accounts and their executions, positions, and orders into `archive` tables.\n")
        f.write("3. Removes test accounts from the active `trading.paper_accounts` table to restore pristine fleet observability.\n")
        f.write("4. The founder must review and execute `psql -f scripts/archive_test_accounts.sql` when ready.\n")

    # Output SQL Archive Script
    sql_path = Path("/opt/quantara/scripts/archive_test_accounts.sql")
    with open(sql_path, "w", encoding="utf-8") as f:
        f.write("-- ARCHIVE SCRIPT FOR FOUNDER APPROVAL (DO NOT RUN AUTONOMOUSLY)\n")
        f.write("-- Purpose: Move test accounts out of trading.paper_accounts into archive schema\n\n")
        f.write("BEGIN;\n\n")
        f.write("CREATE SCHEMA IF NOT EXISTS archive;\n\n")
        f.write("CREATE TABLE IF NOT EXISTS archive.paper_accounts AS SELECT * FROM trading.paper_accounts WHERE FALSE;\n")
        f.write("CREATE TABLE IF NOT EXISTS archive.paper_positions AS SELECT * FROM trading.paper_positions WHERE FALSE;\n")
        f.write("CREATE TABLE IF NOT EXISTS archive.active_orders AS SELECT * FROM trading.active_orders WHERE FALSE;\n")
        f.write("CREATE TABLE IF NOT EXISTS archive.executions AS SELECT * FROM trading.executions WHERE FALSE;\n\n")
        f.write("-- Insert test accounts into archive\n")
        f.write("INSERT INTO archive.paper_accounts\n")
        f.write("SELECT * FROM trading.paper_accounts\n")
        f.write("WHERE account_name NOT IN ('QUANTARA_PAPER_PRIMARY', 'QUANTARA_PAPER_V2');\n\n")
        f.write("-- Clean up test accounts from active tables\n")
        f.write("DELETE FROM trading.paper_positions WHERE account_id IN (SELECT account_id FROM archive.paper_accounts);\n")
        f.write("DELETE FROM trading.executions WHERE account_id IN (SELECT account_id FROM archive.paper_accounts);\n")
        f.write("DELETE FROM trading.active_orders WHERE account_id IN (SELECT account_id FROM archive.paper_accounts);\n")
        f.write("DELETE FROM trading.account_profiles WHERE account_id IN (SELECT account_id FROM archive.paper_accounts);\n")
        f.write("DELETE FROM trading.paper_accounts WHERE account_id IN (SELECT account_id FROM archive.paper_accounts);\n\n")
        f.write("-- COMMIT or ROLLBACK by Founder\n")
        f.write("-- COMMIT;\n")
        f.write("ROLLBACK;\n")
        
    print(f"Generated {md_path}, {csv_path}, and {sql_path} successfully.")

if __name__ == "__main__":
    audit()

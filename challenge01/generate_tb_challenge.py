#!/usr/bin/env python3
"""Challenge 01 generator: trial balance tie-out with seeded errors.

Outputs (standard library only, no pip install needed):
  out/         -> load into FDE_LAB.RAW          (the student's inputs)
  answer_key/  -> load into FDE_LAB.ANSWER_KEY   (do not open until finished)

Injected problems (the answer key lists them):
  E01 UNBALANCED_JE    one journal entry does not balance
  E02 PERIOD_MISMATCH  entry_date falls in March but period_code says February
  E03 TB_GL_BREAK      reported trial balance differs from GL line detail
  D01 DECOY            large but valid accrual; must NOT be flagged

Usage:
  python generate_tb_challenge.py
  python generate_tb_challenge.py --seed 7 --jes-per-month 300
"""
import argparse
import calendar
import csv
import datetime as dt
import random
from collections import defaultdict
from pathlib import Path

COA = [
    ("1000", "Cash", "Asset", "Debit"),
    ("1100", "Accounts Receivable", "Asset", "Debit"),
    ("1200", "Prepaid Expenses", "Asset", "Debit"),
    ("1500", "PP&E, net", "Asset", "Debit"),
    ("2000", "Accounts Payable", "Liability", "Credit"),
    ("2100", "Accrued Liabilities", "Liability", "Credit"),
    ("3000", "Equity", "Equity", "Credit"),
    ("4000", "Revenue", "Revenue", "Credit"),
    ("5000", "Cost of Revenue", "Expense", "Debit"),
    ("6000", "Payroll", "Expense", "Debit"),
    ("6100", "Rent", "Expense", "Debit"),
    ("6200", "Software", "Expense", "Debit"),
    ("6300", "Travel", "Expense", "Debit"),
    ("6400", "Depreciation", "Expense", "Debit"),
]

# (template name, debit account, credit account, min USD, max USD)
TEMPLATES = [
    ("customer_invoice",     "1100", "4000",  5_000, 80_000),
    ("cash_collection",      "1000", "1100",  5_000, 80_000),
    ("vendor_bill_cogs",     "5000", "2000",  1_000, 40_000),
    ("vendor_payment",       "2000", "1000",  1_000, 40_000),
    ("payroll",              "6000", "1000", 20_000, 60_000),
    ("rent_accrual",         "6100", "2100",  8_000, 12_000),
    ("software_bill",        "6200", "2000",    500,  5_000),
    ("travel_accrual",       "6300", "2100",    100,  3_000),
    ("depreciation",         "6400", "1500",  2_000,  4_000),
    ("prepaid_amortization", "6200", "1200",    500,  3_000),
]

PREPARERS = ["jdoe", "asmith", "rpatel", "lchen", "system_sync"]
PERIODS = [(2026, 1), (2026, 2), (2026, 3)]


def fmt(cents: int) -> str:
    """Format integer cents as a decimal string, e.g. 125000 -> '1250.00'."""
    sign = "-" if cents < 0 else ""
    c = abs(cents)
    return f"{sign}{c // 100}.{c % 100:02d}"


def period_code(y: int, m: int) -> str:
    return f"{y}-{m:02d}"


def random_date(rng: random.Random, y: int, m: int) -> dt.date:
    return dt.date(y, m, rng.randint(1, calendar.monthrange(y, m)[1]))


def make_je(je_seq, entry_date, pc, description, source, preparer,
            dr_acct, cr_acct, amount_cents, memo):
    """Build one balanced two-line journal entry (amounts in integer cents)."""
    return {
        "je_id": f"JE{je_seq:06d}",
        "entry_date": entry_date,
        "period_code": pc,
        "description": description,
        "source": source,
        "preparer": preparer,
        "lines": [
            {"account": dr_acct, "debit": amount_cents, "credit": 0, "memo": memo},
            {"account": cr_acct, "debit": 0, "credit": amount_cents, "memo": memo},
        ],
    }


def build_entries(rng: random.Random, jes_per_month: int) -> list:
    entries = []
    for y, m in PERIODS:
        for _ in range(jes_per_month):
            name, dr, cr, lo, hi = rng.choice(TEMPLATES)
            entries.append(make_je(
                je_seq=len(entries) + 1,
                entry_date=random_date(rng, y, m),
                pc=period_code(y, m),
                description=name.replace("_", " ").title(),
                source=rng.choice(["AUTO", "MANUAL"]),
                preparer=rng.choice(PREPARERS),
                dr_acct=dr,
                cr_acct=cr,
                amount_cents=rng.randint(lo * 100, hi * 100),
                memo=name,
            ))
    return entries


def write_csv(path: Path, header, rows) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--jes-per-month", type=int, default=120)
    args = ap.parse_args()

    base = Path(__file__).resolve().parent
    out_dir = base / "out"
    key_dir = base / "answer_key"
    out_dir.mkdir(exist_ok=True)
    key_dir.mkdir(exist_ok=True)

    rng = random.Random(args.seed)
    entries = build_entries(rng, args.jes_per_month)

    # D01: large but valid year-end bonus accrual (decoy, must not be flagged).
    decoy = make_je(
        je_seq=len(entries) + 1,
        entry_date=dt.date(2026, 2, 28),
        pc="2026-02",
        description="Year-End Bonus Accrual",
        source="MANUAL",
        preparer="cfo_office",
        dr_acct="6000",
        cr_acct="2100",
        amount_cents=45_000_000,  # $450,000.00
        memo="year_end_bonus_accrual",
    )
    entries.append(decoy)

    jan = [e for e in entries if e["period_code"] == "2026-01" and e is not decoy]
    feb = [e for e in entries if e["period_code"] == "2026-02" and e is not decoy]

    errors = []

    # E01: unbalanced journal entry. Overstate one credit line by $1,250.00.
    e1 = rng.choice(jan)
    e1["lines"][1]["credit"] += 125_000
    errors.append({
        "error_id": "E01", "error_type": "UNBALANCED_JE", "je_id": e1["je_id"],
        "period_code": e1["period_code"], "account_number": e1["lines"][1]["account"],
        "amount": 125_000,
        "description": "Credit line overstated by 1250.00; JE does not balance",
    })

    # E02: period mismatch. Date moved into March, period_code left at February.
    e2 = rng.choice(feb)
    e2["entry_date"] = dt.date(2026, 3, rng.randint(1, 28))
    errors.append({
        "error_id": "E02", "error_type": "PERIOD_MISMATCH", "je_id": e2["je_id"],
        "period_code": "2026-02", "account_number": e2["lines"][0]["account"],
        "amount": e2["lines"][0]["debit"],
        "description": f"entry_date {e2['entry_date']} is in 2026-03 but period_code is 2026-02",
    })

    # Trial balance: net activity (debit minus credit) per period and account, from GL lines.
    tb = defaultdict(int)
    for e in entries:
        for ln in e["lines"]:
            tb[(e["period_code"], ln["account"])] += ln["debit"] - ln["credit"]

    # E03: reported TB differs from GL detail by $5,000.00 (net debit).
    key = ("2026-03", "4000")
    assert key in tb, "expected revenue activity in 2026-03 for E03"
    tb[key] += 500_000
    errors.append({
        "error_id": "E03", "error_type": "TB_GL_BREAK", "je_id": "",
        "period_code": "2026-03", "account_number": "4000", "amount": 500_000,
        "description": "Reported TB net activity for 4000 is 5000.00 higher than GL detail",
    })

    decoys = [{
        "decoy_id": "D01", "je_id": decoy["je_id"], "period_code": "2026-02",
        "account_number": "6000", "amount": 45_000_000,
        "description": "Year-end bonus accrual, large but supported; should NOT be flagged",
    }]

    # ---- write student inputs ----
    write_csv(out_dir / "coa.csv",
              ["account_number", "account_name", "account_type", "normal_balance"],
              COA)

    write_csv(out_dir / "journal_entry.csv",
              ["je_id", "entry_date", "period_code", "description", "source", "preparer"],
              [(e["je_id"], e["entry_date"].isoformat(), e["period_code"],
                e["description"], e["source"], e["preparer"]) for e in entries])

    line_rows = []
    for e in entries:
        for i, ln in enumerate(e["lines"], start=1):
            line_rows.append((e["je_id"], i, ln["account"],
                              fmt(ln["debit"]), fmt(ln["credit"]), ln["memo"]))
    write_csv(out_dir / "journal_line.csv",
              ["je_id", "line_no", "account_number", "debit", "credit", "memo"],
              line_rows)

    write_csv(out_dir / "trial_balance.csv",
              ["period_code", "account_number", "net_activity"],
              [(pc, acct, fmt(net)) for (pc, acct), net in sorted(tb.items())])

    # ---- write answer key ----
    write_csv(key_dir / "injected_errors.csv",
              ["error_id", "error_type", "je_id", "period_code",
               "account_number", "amount", "description"],
              [(r["error_id"], r["error_type"], r["je_id"], r["period_code"],
                r["account_number"], fmt(r["amount"]), r["description"]) for r in errors])

    write_csv(key_dir / "decoys.csv",
              ["decoy_id", "je_id", "period_code", "account_number", "amount", "description"],
              [(d["decoy_id"], d["je_id"], d["period_code"], d["account_number"],
                fmt(d["amount"]), d["description"]) for d in decoys])

    # ---- console summary (sanity check, no answers revealed on screen beyond counts) ----
    debits, credits = defaultdict(int), defaultdict(int)
    for e in entries:
        for ln in e["lines"]:
            debits[e["period_code"]] += ln["debit"]
            credits[e["period_code"]] += ln["credit"]
    print(f"Seed {args.seed}: {len(entries)} journal entries, {len(line_rows)} lines, {len(tb)} TB rows")
    for pc in sorted(debits):
        print(f"  {pc}: debits {fmt(debits[pc])}  credits {fmt(credits[pc])}  diff {fmt(debits[pc] - credits[pc])}")
    print(f"Answer key written: {len(errors)} injected errors, {len(decoys)} decoy(s) -> {key_dir}")
    print(f"Student inputs written to {out_dir}")


if __name__ == "__main__":
    main()

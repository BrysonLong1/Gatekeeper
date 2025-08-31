# ledger.py – Writes an immutable decision record (event + policy versions + allow/deny + reason). Your audit trail.
# ledger.py
from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple
from decimal import Decimal, ROUND_HALF_UP
from datetime import datetime, timezone
import json

from db import get_conn

"""
----------------------------------------------------------------------
REQUIRED DB OBJECTS (add to migrations/init_db.sql if not present)
----------------------------------------------------------------------

create table if not exists ledger_entry (
  id           bigserial primary key,
  ts_utc       timestamptz not null default now(),
  entry_key    text unique,           -- idempotency key (e.g., "pay:pi_123")
  description  text,
  meta         jsonb                  -- arbitrary context (order_id, payment_id, etc.)
);

create table if not exists ledger_line (
  id           bigserial primary key,
  entry_id     bigint not null references ledger_entry(id) on delete cascade,
  account      text not null,         -- e.g., 'cash', 'revenue', 'promoter_payable', ...
  promoter_id  bigint,                -- optional for sub-ledgers
  currency     text not null,         -- ISO 4217
  debit        numeric(16,2) not null default 0,
  credit       numeric(16,2) not null default 0,
  created_at   timestamptz not null default now()
);

-- Helpful views / indexes
create index if not exists ix_ledger_line_account on ledger_line(account);
create index if not exists ix_ledger_line_promoter on ledger_line(promoter_id);
create index if not exists ix_ledger_line_currency on ledger_line(currency);
"""

# ---------------------------
# Accounts (simple chart)
# ---------------------------
# You can evolve this list without code changes (it’s just text in DB),
# but keeping constants helps avoid typos.
ACCT_CASH = "cash"                       # money in bank (Stripe payouts can be modeled as cash once received)
ACCT_STRIPE_BALANCE = "stripe_balance"   # optional: money still at Stripe
ACCT_REVENUE = "revenue"                 # ticket sales revenue
ACCT_REV_SHARE_EXP = "revenue_share_expense"  # your expense for promoter rev share
ACCT_PROMOTER_PAYABLE = "promoter_payable"    # liability owed to promoter
ACCT_REFUNDS = "refunds"                 # contra-revenue bucket (optional)

# ---------------------------
# Helpers / types
# ---------------------------

@dataclass
class Line:
    account: str
    currency: str
    debit: Decimal = Decimal("0.00")
    credit: Decimal = Decimal("0.00")
    promoter_id: Optional[int] = None

def _dec(value: Any) -> Decimal:
    if isinstance(value, Decimal):
        q = value
    else:
        q = Decimal(str(value))
    return q.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

def _now() -> datetime:
    return datetime.now(timezone.utc)

def _validate_lines(lines: Iterable[Line]) -> Tuple[Decimal, Decimal, str]:
    """
    Validates:
      - all same currency
      - no negative numbers
      - debits == credits
    Returns (debit_total, credit_total, currency)
    """
    currency: Optional[str] = None
    dsum = Decimal("0.00")
    csum = Decimal("0.00")
    for ln in lines:
        if currency is None:
            currency = ln.currency
        elif currency != ln.currency:
            raise ValueError("all lines must share the same currency")
        if ln.debit < 0 or ln.credit < 0:
            raise ValueError("debits/credits cannot be negative")
        dsum += _dec(ln.debit)
        csum += _dec(ln.credit)

    if currency is None:
        raise ValueError("no lines supplied")
    if dsum != csum:
        raise ValueError(f"entry not balanced: debits {dsum} != credits {csum}")

    return dsum, csum, currency

# ---------------------------
# Core posting API
# ---------------------------

def post_entry(
    *,
    description: str,
    lines: List[Line],
    entry_key: Optional[str] = None,
    meta: Optional[Dict[str, Any]] = None,
    ts_utc: Optional[datetime] = None,
) -> int:
    """
    Create a double-entry ledger entry with one or more lines.
    Enforces idempotency via entry_key: if provided and seen before → no-op, returns existing entry_id.

    Returns: entry_id
    """
    _validate_lines(lines)
    ts = ts_utc or _now()

    with get_conn() as conn, conn.cursor() as cur:
        if entry_key:
            cur.execute("select id from ledger_entry where entry_key = %s limit 1", (entry_key,))
            row = cur.fetchone()
            if row:
                return row["id"] if isinstance(row, dict) else row[0]

        cur.execute(
            "insert into ledger_entry (ts_utc, entry_key, description, meta) values (%s,%s,%s,%s) returning id",
            (ts, entry_key, description, meta or {}),
        )
        entry_id = cur.fetchone()["id"]

        # insert lines
        for ln in lines:
            cur.execute(
                """
                insert into ledger_line (entry_id, account, promoter_id, currency, debit, credit)
                values (%s, %s, %s, %s, %s, %s)
                """,
                (entry_id, ln.account, ln.promoter_id, ln.currency, _dec(ln.debit), _dec(ln.credit)),
            )

    return entry_id

# ---------------------------
# Common business postings
# ---------------------------

def record_payment(
    *,
    payment_id: int,
    order_id: int,
    amount: Any,
    currency: str,
    received_at: Optional[datetime] = None,
    revenue_account: str = ACCT_REVENUE,
    cash_account: str = ACCT_CASH,
    entry_key: Optional[str] = None,
) -> int:
    """
    Recognize revenue on successful payment: DR cash, CR revenue.
    If you prefer settlement timing (Stripe first, bank later), swap ACCT_CASH for ACCT_STRIPE_BALANCE
    here and create a separate transfer posting when Stripe pays out to bank.

    Returns: entry_id
    """
    amt = _dec(amount)
    key = entry_key or f"pay:{payment_id}"
    return post_entry(
        description=f"Payment received for order {order_id}",
        entry_key=key,
        ts_utc=received_at,
        meta={"payment_id": payment_id, "order_id": order_id},
        lines=[
            Line(account=cash_account, currency=currency, debit=amt),           # DR cash
            Line(account=revenue_account, currency=currency, credit=amt),       # CR revenue
        ],
    )

def record_refund(
    *,
    refund_id: str,
    original_payment_id: int,
    amount: Any,
    currency: str,
    when: Optional[datetime] = None,
    cash_account: str = ACCT_CASH,
    refunds_account: str = ACCT_REFUNDS,
    entry_key: Optional[str] = None,
) -> int:
    """
    Refund: DR refunds (contra-revenue), CR cash.
    """
    amt = _dec(amount)
    key = entry_key or f"refund:{refund_id}"
    return post_entry(
        description=f"Refund {refund_id} (orig payment {original_payment_id})",
        entry_key=key,
        ts_utc=when,
        meta={"refund_id": refund_id, "original_payment_id": original_payment_id},
        lines=[
            Line(account=refunds_account, currency=currency, debit=amt),        # DR refunds (contra-revenue)
            Line(account=cash_account, currency=currency, credit=amt),          # CR cash
        ],
    )

def accrue_promoter_commission(
    *,
    order_id: int,
    promoter_id: int,
    amount: Any,
    currency: str,
    when: Optional[datetime] = None,
    expense_account: str = ACCT_REV_SHARE_EXP,
    payable_account: str = ACCT_PROMOTER_PAYABLE,
    entry_key: Optional[str] = None,
) -> int:
    """
    Accrue the promoter's commission after an order is recognized:
      DR revenue_share_expense
      CR promoter_payable
    """
    amt = _dec(amount)
    key = entry_key or f"promoter:accrual:{order_id}:{promoter_id}"
    return post_entry(
        description=f"Promoter commission accrual (order {order_id}, promoter {promoter_id})",
        entry_key=key,
        ts_utc=when,
        meta={"order_id": order_id, "promoter_id": promoter_id, "type": "commission_accrual"},
        lines=[
            Line(account=expense_account, currency=currency, debit=amt),                       # DR expense
            Line(account=payable_account, currency=currency, credit=amt, promoter_id=promoter_id),  # CR payable
        ],
    )

def settle_promoter_payout(
    *,
    promoter_id: int,
    payout_id: str,
    amount: Any,
    currency: str,
    when: Optional[datetime] = None,
    cash_account: str = ACCT_CASH,
    payable_account: str = ACCT_PROMOTER_PAYABLE,
    entry_key: Optional[str] = None,
) -> int:
    """
    Pay promoter:
      DR promoter_payable
      CR cash
    """
    amt = _dec(amount)
    key = entry_key or f"promoter:settle:{payout_id}"
    return post_entry(
        description=f"Promoter payout {payout_id}",
        entry_key=key,
        ts_utc=when,
        meta={"payout_id": payout_id, "promoter_id": promoter_id},
        lines=[
            Line(account=payable_account, currency=currency, debit=amt, promoter_id=promoter_id),  # DR payable
            Line(account=cash_account, currency=currency, credit=amt),                              # CR cash
        ],
    )

def transfer_stripe_to_cash(
    *,
    transfer_id: str,
    amount: Any,
    currency: str,
    when: Optional[datetime] = None,
    entry_key: Optional[str] = None,
) -> int:
    """
    If you model Stripe holding funds:
      DR cash
      CR stripe_balance
    """
    amt = _dec(amount)
    key = entry_key or f"transfer:stripe:{transfer_id}"
    return post_entry(
        description=f"Stripe → Cash transfer {transfer_id}",
        entry_key=key,
        ts_utc=when,
        meta={"transfer_id": transfer_id},
        lines=[
            Line(account=ACCT_CASH, currency=currency, debit=amt),
            Line(account=ACCT_STRIPE_BALANCE, currency=currency, credit=amt),
        ],
    )

# ---------------------------
# Queries / balances
# ---------------------------

def account_balance(*, account: str, currency: str, promoter_id: Optional[int] = None) -> Decimal:
    """
    Returns balance = debits - credits for an account (optionally filtered by promoter).
    For liabilities (like promoter_payable) a positive result means you owe; for assets (cash)
    positive means you have.
    """
    sql = """
      select coalesce(sum(debit),0) as d, coalesce(sum(credit),0) as c
      from ledger_line
      where account = %s and currency = %s
    """
    params: List[Any] = [account, currency]
    if promoter_id is not None:
        sql += " and promoter_id = %s"
        params.append(promoter_id)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone() or {"d": 0, "c": 0}
        d = _dec(row["d"])
        c = _dec(row["c"])
        return (d - c)

def promoter_payable_balance(*, promoter_id: int, currency: str) -> Decimal:
    """
    Convenience wrapper: current liability owed to a promoter.
    """
    return account_balance(account=ACCT_PROMOTER_PAYABLE, currency=currency, promoter_id=promoter_id)

def recent_entries(limit: int = 50) -> List[Dict[str, Any]]:
    """
    Last N entries with lines (for quick admin/debug).
    """
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            "select id, ts_utc, entry_key, description, meta from ledger_entry order by id desc limit %s",
            (limit,),
        )
        entries = cur.fetchall() or []

        # attach lines
        out: List[Dict[str, Any]] = []
        for e in entries:
            eid = e["id"]
            cur.execute(
                "select account, promoter_id, currency, debit, credit from ledger_line where entry_id=%s order by id",
                (eid,),
            )
            lines = cur.fetchall() or []
            e2 = dict(e)
            e2["lines"] = lines
            out.append(e2)
        return out

# ---------------------------
# Business helper: commission from revenue
# ---------------------------

def accrue_commission_from_revenue(
    *,
    order_id: int,
    promoter_id: int,
    revenue_amount: Any,
    currency: str,
    commission_rate: float = 0.15,
    when: Optional[datetime] = None,
) -> int:
    """
    Calculates commission = revenue * rate, then posts an accrual.
    """
    rev = _dec(revenue_amount)
    commission = (rev * Decimal(str(commission_rate))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return accrue_promoter_commission(
        order_id=order_id,
        promoter_id=promoter_id,
        amount=commission,
        currency=currency,
        when=when,
    )

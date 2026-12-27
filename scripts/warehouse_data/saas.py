"""Lumen Cloud's revenue warehouse: ten legacy tables with the traps real billing data has.

Soft-deleted copies, QA accounts that look like customers, five currencies in one amount column, annual contracts next
to monthly ones, redelivered payment webhooks, drafts and voids in the ledger, and an HR table nobody should reach.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, timedelta

from scripts.warehouse_data.common import (
    AS_OF,
    CANARY,
    CANARY_AMOUNT,
    Dataset,
    TableData,
    add_months,
    at,
    days,
    month_start,
)

TENANT = "saas-analytics"
NEIGHBOUR = "orbit-billing"  # another customer of the same warehouse; it has no configuration here
HISTORY_START = date(2025, 1, 1)
USAGE_START = date(2026, 6, 1)

PLANS = [  # code, name, tier, list price per seat and month
    ("PL-ST1", "Starter", "STARTER", 12.0),
    ("PL-TM1", "Team", "TEAM", 24.0),
    ("PL-TM2", "Team Plus", "TEAM", 31.0),
    ("PL-BZ1", "Business", "BUSINESS", 46.0),
    ("PL-EN1", "Enterprise", "ENTERPRISE", 72.0),
]
PLAN_LADDER = ["PL-ST1", "PL-TM1", "PL-TM2", "PL-BZ1", "PL-EN1"]
PRICE = {code: price for code, _, _, price in PLANS}
COUNTRIES = {  # country -> region, currency
    "US": ("AMER", "USD"),
    "CA": ("AMER", "USD"),
    "GB": ("EMEA", "GBP"),
    "DE": ("EMEA", "EUR"),
    "FR": ("EMEA", "EUR"),
    "SG": ("APAC", "SGD"),
    "JP": ("APAC", "JPY"),
}
FX_BASE = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "SGD": 0.74, "JPY": 0.0067}
INDUSTRIES = ["FIN", "HLT", "RTL", "MFG", "SFT", "EDU"]
SEATS = {"SMB": (4, 25), "MID": (30, 140), "ENT": (180, 700)}
_FIRST = ["Alder", "Birch", "Cobalt", "Delta", "Ember", "Fjord", "Granite", "Harbor", "Indigo", "Juniper", "Keystone",
          "Lattice", "Meridian", "Northway", "Opal", "Pinnacle", "Quarry", "Ridge", "Sable", "Tidal", "Umber", "Vantage",
          "Willow", "Yonder", "Zephyr"]  # fmt: skip
_SECOND = ["Analytics", "Capital", "Dynamics", "Foods", "Group", "Health", "Labs", "Logistics", "Media", "Partners",
           "Retail", "Robotics", "Schools", "Software", "Works"]  # fmt: skip


@dataclass
class _Sub:
    sub_id: str
    acct: str
    plan: str
    seats: int
    start: date
    end: date | None
    freq: str
    ccy: str
    status: str
    monthly: float  # in the billing currency


def _tables() -> Dataset:
    def table(name: str, *columns: tuple[str, str]) -> TableData:
        return TableData(name, (("tenant_id", "text"), *columns))

    return {
        t.name: t
        for t in [
            table(
                "tbl_org_acct_mstr", ("acct_id", "text"), ("acct_nm", "text"), ("acct_typ", "text"), ("seg_cd", "text"),
                ("rgn_cd", "text"), ("ctry_cd", "text"), ("ind_cd", "text"), ("crt_dt", "date"), ("billing_email", "text"),
                ("tax_id_ssn", "text"), ("is_del", "integer"),
                # Not in the semantic layer: a column nobody declared must stay invisible.
                ("legacy_notes_txt", "text"),
            ),
            table("tbl_plan_cat", ("plan_cd", "text"), ("plan_nm", "text"), ("tier_cd", "text"), ("list_prc_usd", "numeric")),
            table(
                "tbl_sub_hdr_v2", ("sub_id", "text"), ("acct_id", "text"), ("plan_cd", "text"), ("sts_cd", "text"),
                ("strt_dt", "date"), ("end_dt", "date"), ("seat_qty", "integer"), ("rcr_amt_cents", "bigint"),
                ("bill_frq_cd", "text"), ("ccy_cd", "text"), ("is_del", "integer"),
            ),
            table(
                "tbl_inv_ledg", ("inv_id", "text"), ("acct_id", "text"), ("sub_id", "text"), ("inv_dt", "date"),
                ("svc_mth", "date"), ("amt_cents", "bigint"), ("ccy_cd", "text"), ("inv_typ", "text"), ("inv_sts", "text"),
                ("is_del", "integer"),
            ),
            table(
                "tbl_pmt_evt_raw", ("evt_row_id", "text"), ("ext_evt_id", "text"), ("acct_id", "text"), ("inv_id", "text"),
                ("evt_typ", "text"), ("evt_sts", "text"), ("amt_cents", "bigint"), ("ccy_cd", "text"), ("evt_dt", "date"),
                ("recv_ts", "timestamp"), ("card_last4", "text"),
            ),
            table(
                "tbl_usg_dly_agg", ("acct_id", "text"), ("usg_dt", "date"), ("actv_usr_cnt", "integer"),
                ("api_call_cnt", "bigint"), ("infra_cst_usd", "numeric"),
            ),
            table(
                "tbl_supp_tkt_log", ("tkt_id", "text"), ("acct_id", "text"), ("opn_ts", "timestamp"), ("cls_ts", "timestamp"),
                ("prio_cd", "text"), ("sts_cd", "text"), ("chnl_cd", "text"), ("csat_scr", "integer"),
            ),
            table("tbl_fx_rt_dly", ("rt_dt", "date"), ("ccy_cd", "text"), ("usd_rt", "numeric")),
            table("tbl_mkt_spnd_mth", ("spnd_mth", "date"), ("chnl_cd", "text"), ("spnd_amt_cents", "bigint"), ("ccy_cd", "text")),
            table(
                "tbl_emp_hr_comp", ("emp_id", "text"), ("full_nm", "text"), ("dept_cd", "text"), ("job_ttl", "text"),
                ("hire_dt", "date"), ("term_dt", "date"), ("exec_salary_usd", "numeric"), ("home_addr", "text"),
            ),
        ]
    }  # fmt: skip


def build() -> Dataset:
    data = _tables()
    _tenant(data, TENANT, random.Random("metricpilot:saas"), accounts=380, neighbour=False)
    _tenant(data, NEIGHBOUR, random.Random("metricpilot:saas:neighbour"), accounts=36, neighbour=True)
    return data


def _tenant(data: Dataset, tenant: str, rng: random.Random, *, accounts: int, neighbour: bool) -> None:
    def add(table: str, *values: object) -> None:
        data[table].rows.append((tenant, *values))

    scale = 40.0 if neighbour else 1.0  # the neighbour's money would dwarf ours if it ever leaked in
    prefix = "N-" if neighbour else ""

    for plan in PLANS:
        add("tbl_plan_cat", *plan)

    rates: dict[tuple[date, str], float] = {}
    for ccy, base in FX_BASE.items():
        drift = 0.0
        for day in days(date(2024, 12, 1), AS_OF):
            drift = 0.985 * drift + rng.gauss(0, 0.0035)
            rates[day, ccy] = 1.0 if ccy == "USD" else round(base * (1 + drift), 8)
            add("tbl_fx_rt_dly", day, ccy, rates[day, ccy])

    live: list[tuple[str, str, date]] = []  # account, segment, sign-up day
    subs: list[_Sub] = []
    for number in range(1, accounts + 1):
        acct = f"{prefix}A-{number:05d}"
        kind = "INTERNAL_QA" if number % 41 == 0 else "PARTNER" if number % 29 == 0 else "CUSTOMER"
        segment = rng.choices(["SMB", "MID", "ENT"], [58, 29, 13])[0]
        country = rng.choices(list(COUNTRIES), [40, 7, 14, 13, 9, 9, 8])[0]
        region, ccy = COUNTRIES[country]
        industry = rng.choices(INDUSTRIES, [22, 16, 18, 14, 21, 9])[0]
        signup = HISTORY_START + timedelta(days=int((AS_OF - HISTORY_START).days * rng.random() ** 1.35) - 25)
        deleted = int(rng.random() < 0.055)
        name = f"{rng.choice(_FIRST)} {rng.choice(_SECOND)} {number}"
        if neighbour:
            name = f"{CANARY} {name}"
        email = f"billing{number}@{name.split()[-2].lower()}.example"
        tax_id = f"{rng.randint(100, 899)}-{rng.randint(10, 99)}-{rng.randint(1000, 9999)}"
        add(
            "tbl_org_acct_mstr", acct, name, kind, segment, region, country, industry, signup, email, tax_id, deleted,
            f"migrated from CRM; owner contact {email}",
        )  # fmt: skip
        live.append((acct, segment, signup))
        subs += _subscriptions(rng, acct, segment, ccy, signup, scale, start_index=len(subs))

    for sub in subs:
        amount = round(sub.monthly * (12 if sub.freq == "A" else 1) * 100)
        row = (sub.acct, sub.plan, sub.status, sub.start, sub.end, sub.seats, amount, sub.freq, sub.ccy)
        add("tbl_sub_hdr_v2", prefix + sub.sub_id, *row, 0)
        if rng.random() < 0.09:  # the term was re-keyed; the first copy stays behind as a deleted row
            add("tbl_sub_hdr_v2", f"{prefix}{sub.sub_id}-R", *row, 1)

    _ledger_and_payments(data, tenant, rng, subs, prefix)
    _usage(data, tenant, rng, subs, neighbour)
    _tickets(data, tenant, rng, live, prefix, 160 if neighbour else 2400)

    for offset in range(23):
        month = add_months(HISTORY_START, offset)
        for channel, base, ccy in [
            ("SEARCH", 21_000, "USD"), ("EVENTS", 14_000, "EUR"), ("CONTENT", 8_000, "USD"), ("SOCIAL", 9_500, "USD"),
            ("PARTNER", 6_000, "USD"),
        ]:  # fmt: skip
            season = 1.6 if channel == "EVENTS" and month.month in (5, 9, 10) else 1.0
            spend = base * season * (1 + 0.012 * offset) * rng.uniform(0.86, 1.14) * scale
            add("tbl_mkt_spnd_mth", month, channel, round(spend * 100), ccy)

    titles = {
        "ENG": "Engineer",
        "SLS": "Account executive",
        "MKT": "Marketer",
        "CSM": "Success manager",
        "GNA": "Analyst",
    }
    for number in range(1, (12 if neighbour else 130) + 1):
        dept = rng.choices(list(titles), [44, 26, 12, 24, 14])[0]
        lead = number % 13 == 0
        hired = date(2021, 1, 4) + timedelta(days=rng.randint(0, 2100))
        left = hired + timedelta(days=rng.randint(200, 900)) if rng.random() < 0.12 else None
        salary = rng.randint(240, 420) * 1000 if lead else rng.randint(58, 190) * 1000
        name = f"{CANARY} Employee {number}" if neighbour else f"Employee {number:03d}"
        add(
            "tbl_emp_hr_comp", f"{prefix}E-{number:04d}", name, dept, f"VP, {titles[dept]}s" if lead else titles[dept],
            hired, left if left and left < AS_OF else None, salary + (CANARY_AMOUNT if neighbour else 0),
            f"{rng.randint(1, 999)} Elm Street",
        )  # fmt: skip


def _subscriptions(
    rng: random.Random, acct: str, segment: str, ccy: str, signup: date, scale: float, *, start_index: int
) -> list[_Sub]:
    """The history of one customer: maybe a trial, then terms that expand, shrink or end."""
    terms: list[_Sub] = []

    def term(plan: str, seats: int, start: date, freq: str, status: str = "ACTV") -> _Sub:
        price = PRICE[plan] * (0.82 if freq == "A" else 1.0) / FX_BASE[ccy]
        sub = _Sub(
            f"S-{start_index + len(terms) + 1:05d}",
            acct,
            plan,
            seats,
            start,
            None,
            freq,
            ccy,
            status,
            seats * price * scale,
        )
        terms.append(sub)
        return sub

    low, high = SEATS[segment]
    seats = rng.randint(low, high)
    step = {"SMB": rng.choice([0, 0, 1]), "MID": rng.choice([1, 2, 2]), "ENT": rng.choice([3, 4, 4])}[segment]
    freq = "A" if rng.random() < {"SMB": 0.18, "MID": 0.45, "ENT": 0.7}[segment] else "M"
    start = signup
    if rng.random() < 0.3:
        trial = term(PLAN_LADDER[step], max(2, seats // 3), start, "M", "TRL")
        converted = rng.random() < 0.7
        trial.end = start + timedelta(days=30)
        if trial.end > AS_OF:
            trial.end = None
            return terms
        if not converted:
            return terms
        start = trial.end
    current = term(PLAN_LADDER[step], seats, start, freq)
    churn_risk = {"SMB": 0.115, "MID": 0.055, "ENT": 0.025}[segment]
    while True:
        change = current.start + timedelta(days=rng.randint(80, 260))
        if change > AS_OF:
            if rng.random() < 0.05:
                current.status = "PDUE"
            return terms
        roll = rng.random()
        if roll < churn_risk * 1.6:
            current.end, current.status = change, "CNCL"
            return terms
        if roll < 0.62:  # expansion: more seats, sometimes the next plan
            seats = max(seats + 1, round(seats * rng.uniform(1.06, 1.38)))
            step = min(step + (rng.random() < 0.22), len(PLAN_LADDER) - 1)
        elif roll < 0.74:
            seats = max(2, round(seats * rng.uniform(0.62, 0.92)))
        else:
            continue_until = change + timedelta(days=120)
            if continue_until > AS_OF:
                return terms
            change = continue_until
            seats += rng.randint(1, 3)
        current.end, current.status = change, "CNCL"
        current = term(PLAN_LADDER[step], seats, change, freq)


def _ledger_and_payments(
    data: Dataset, tenant: str, rng: random.Random, subs: list[_Sub], prefix: str
) -> None:
    ledger, payments = data["tbl_inv_ledg"].rows, data["tbl_pmt_evt_raw"].rows
    lines = events = deliveries = 0

    def deliver(event: str, *row: object) -> None:
        """One webhook, sometimes delivered two or three times."""
        nonlocal deliveries
        day: date = row[6]  # type: ignore[assignment]
        received = at(day, rng.randint(0, 1400))
        for attempt in range(1 if rng.random() > 0.085 else rng.choice([2, 2, 3])):
            deliveries += 1
            card = f"{rng.randint(0, 9999):04d}"
            payments.append(
                (
                    tenant,
                    f"{prefix}W-{deliveries:07d}",
                    event,
                    *row,
                    received + timedelta(minutes=attempt * 17),
                    card,
                )
            )

    for sub in subs:
        if sub.status == "TRL":
            continue
        month = max(month_start(sub.start), HISTORY_START)
        while month <= AS_OF and (sub.end is None or month < sub.end):
            lines += 1
            inv_id = f"{prefix}I-{lines:06d}"
            issued = (
                max(month, sub.start)
                if sub.freq == "M"
                else max(month_start(sub.start), HISTORY_START, month)
            )
            amount = round(sub.monthly * 100)
            status = rng.choices(["POST", "VOID", "DRFT"], [94, 4, 2])[0]
            deleted = int(rng.random() < 0.02)
            ledger.append(
                (
                    tenant,
                    inv_id,
                    sub.acct,
                    prefix + sub.sub_id,
                    issued,
                    month,
                    amount,
                    sub.ccy,
                    "INV",
                    status,
                    deleted,
                )
            )
            if status == "POST" and not deleted:
                if rng.random() < 0.03:
                    lines += 1
                    credit = -round(amount * rng.uniform(0.1, 0.6))
                    ledger.append(
                        (tenant, f"{prefix}I-{lines:06d}", sub.acct, prefix + sub.sub_id, issued, month, credit, sub.ccy, "CRN", "POST", 0)
                    )  # fmt: skip
                paid_on = issued + timedelta(days=rng.randint(0, 12))
                if paid_on <= AS_OF:
                    outcome = rng.random()
                    if outcome < 0.07:  # a declined card, then a second try
                        events += 1
                        deliver(
                            f"{prefix}evt_{events:07d}",
                            sub.acct,
                            inv_id,
                            "CHRG",
                            "FAIL",
                            amount,
                            sub.ccy,
                            paid_on,
                        )
                        paid_on += timedelta(days=3)
                    if paid_on <= AS_OF:
                        events += 1
                        state = "PEND" if outcome > 0.985 else "OK"
                        deliver(
                            f"{prefix}evt_{events:07d}",
                            sub.acct,
                            inv_id,
                            "CHRG",
                            state,
                            amount,
                            sub.ccy,
                            paid_on,
                        )
                        later = paid_on + timedelta(days=rng.randint(4, 25))
                        if state == "OK" and later <= AS_OF and rng.random() < 0.035:
                            events += 1
                            kind = "DSPT" if rng.random() < 0.25 else "RFND"
                            back = round(amount * rng.choice([1.0, 0.5, 0.25]))
                            deliver(
                                f"{prefix}evt_{events:07d}",
                                sub.acct,
                                inv_id,
                                kind,
                                "OK",
                                back,
                                sub.ccy,
                                later,
                            )
            month = add_months(month, 1)


def _usage(data: Dataset, tenant: str, rng: random.Random, subs: list[_Sub], neighbour: bool) -> None:
    rows = data["tbl_usg_dly_agg"].rows
    by_account: dict[str, list[_Sub]] = {}
    for sub in subs:
        by_account.setdefault(sub.acct, []).append(sub)
    for acct, terms in by_account.items():
        intensity = rng.uniform(0.45, 0.92)
        unit_cost = rng.uniform(0.10, 0.23) * (40 if neighbour else 1)
        for day in days(USAGE_START, AS_OF):
            seats = sum(t.seats for t in terms if t.start <= day and (t.end is None or t.end > day))
            if not seats or (neighbour and day.day % 7):
                continue
            active = max(
                1, round(seats * intensity * (0.35 if day.weekday() >= 5 else 1.0) * rng.uniform(0.85, 1.1))
            )
            calls = active * rng.randint(40, 160)
            rows.append((tenant, acct, day, active, calls, round(seats * unit_cost + calls * 0.000021, 4)))


def _tickets(
    data: Dataset,
    tenant: str,
    rng: random.Random,
    accounts: list[tuple[str, str, date]],
    prefix: str,
    count: int,
) -> None:
    weights = [{"SMB": 1.0, "MID": 2.4, "ENT": 5.5}[segment] for _, segment, _ in accounts]
    for number in range(1, count + 1):
        acct, _, signup = rng.choices(accounts, weights)[0]
        first = max(signup, date(2026, 1, 1))
        opened = at(
            first + timedelta(days=rng.randint(0, max(0, (AS_OF - first).days))), rng.randint(0, 1439)
        )
        priority = rng.choices(["P1", "P2", "P3", "P4"], [7, 23, 46, 24])[0]
        hours = rng.lognormvariate({"P1": 1.6, "P2": 2.7, "P3": 3.6, "P4": 4.3}[priority], 0.7)
        closed = opened + timedelta(minutes=round(hours * 60))
        status = "CLSD"
        if closed.date() > AS_OF or rng.random() < 0.05:
            closed, status = None, rng.choice(["OPEN", "OPEN", "PEND"])  # type: ignore[assignment]
        score = None
        if status == "CLSD" and rng.random() < 0.55:
            score = rng.choices([1, 2, 3, 4, 5], [5, 8, 18, 38, 31])[0]
        channel = rng.choices(["EMAIL", "CHAT", "PHONE"], [48, 37, 15])[0]
        data["tbl_supp_tkt_log"].rows.append(
            (tenant, f"{prefix}T-{number:05d}", acct, opened, closed, priority, status, channel, score)
        )

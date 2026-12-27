"""The fifteen governed KPIs, computed a second time in plain Python from the generated rows.

No SQL, no semantic layer, no sandbox. When this module and a compiled KPI agree to the cent, neither of them has a
wrong join, a lost filter or a double count, unless both have the same one.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from typing import Any

from scripts.warehouse_data.common import AS_OF, Dataset

Row = dict[str, Any]
Groups = dict[str | None, float]
Key = Callable[[Row], str]


def months_before(day: date, months: int) -> date:
    index = day.year * 12 + day.month - 1 - months
    year, month = index // 12, index % 12 + 1
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last))


def percentile(values: Iterable[float], share: float) -> float:
    """Linear interpolation between ranks, as PERCENTILE_CONT defines it."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * share
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


class SaasOracle:
    """Lumen Cloud."""

    def __init__(self, data: Dataset, tenant_id: str) -> None:
        def rows(table: str) -> list[Row]:
            return list(data[table].dicts(tenant_id))

        self.accounts = {
            row["acct_id"]: row
            for row in rows("tbl_org_acct_mstr")
            if row["is_del"] == 0 and row["acct_typ"] != "INTERNAL_QA"
        }
        self.tiers = {row["plan_cd"]: row["tier_cd"] for row in rows("tbl_plan_cat")}
        self.rates = {(row["ccy_cd"], row["rt_dt"]): float(row["usd_rt"]) for row in rows("tbl_fx_rt_dly")}
        self.subs = [row for row in rows("tbl_sub_hdr_v2") if row["is_del"] == 0 and row["sts_cd"] != "TRL"]
        self.lines = [row for row in rows("tbl_inv_ledg") if row["is_del"] == 0 and row["inv_sts"] == "POST"]
        self.events = rows("tbl_pmt_evt_raw")
        self.usage = rows("tbl_usg_dly_agg")
        self.spend = rows("tbl_mkt_spnd_mth")

    def _live(self, day: date) -> list[Row]:
        return [s for s in self.subs if s["strt_dt"] <= day and (s["end_dt"] is None or s["end_dt"] > day)]

    def _monthly(self, sub: Row, rate_day: date) -> float:
        amount = sub["rcr_amt_cents"] / 12 if sub["bill_frq_cd"] == "A" else sub["rcr_amt_cents"]
        return float(amount) / 100 * self.rates[sub["ccy_cd"], rate_day]

    def group(self, name: str | None) -> Key:
        """What a KPI dimension means, for a row that has an acct_id."""
        columns = {"segment": "seg_cd", "region": "rgn_cd", "industry": "ind_cd"}
        if name is None:
            return lambda row: ""
        if name == "plan_tier":
            return lambda row: self.tiers[row["plan_cd"]]
        if name == "currency":
            return lambda row: str(row["ccy_cd"])
        return lambda row: str(self.accounts[row["acct_id"]][columns[name]])

    def mrr_usd(self, by: str | None = None, day: date = AS_OF) -> Groups:
        key, total = self.group(by), defaultdict[str | None, float](float)
        for sub in self._live(day):
            if sub["acct_id"] in self.accounts:
                total[key(sub)] += self._monthly(sub, day)
        return dict(total)

    def arr_usd(self, by: str | None = None) -> Groups:
        return {name: 12 * value for name, value in self.mrr_usd(by).items()}

    def net_revenue_retention(self, by: str | None = None, months: int = 12) -> Groups:
        base, now = defaultdict[str, float](float), defaultdict[str, float](float)
        for sub in self._live(months_before(AS_OF, months)):
            base[sub["acct_id"]] += self._monthly(sub, AS_OF)
        for sub in self._live(AS_OF):
            now[sub["acct_id"]] += self._monthly(sub, AS_OF)
        key = self.group(by)
        then_total, now_total = defaultdict[str | None, float](float), defaultdict[str | None, float](float)
        for account, amount in base.items():
            if account in self.accounts:
                group = key({"acct_id": account})
                then_total[group] += amount
                now_total[group] += now.get(account, 0.0)
        return {group: 100 * now_total[group] / then_total[group] for group in then_total}

    def gross_logo_churn(self, by: str | None = None, months: int = 12) -> Groups:
        base = {s["acct_id"] for s in self._live(months_before(AS_OF, months))} & set(self.accounts)
        live = {s["acct_id"] for s in self._live(AS_OF)}
        key, all_, lost = self.group(by), defaultdict[str | None, int](int), defaultdict[str | None, int](int)
        for account in base:
            group = key({"acct_id": account})
            all_[group] += 1
            lost[group] += account not in live
        return {group: 100 * lost[group] / all_[group] for group in all_}

    def net_cash_collected_usd(self, by: str | None = None) -> Groups:
        first: dict[str, Row] = {}
        for event in sorted(self.events, key=lambda e: (e["recv_ts"], e["evt_row_id"])):
            first.setdefault(event["ext_evt_id"], event)
        key, total = self.group(by), defaultdict[str | None, float](float)
        for event in first.values():
            if event["evt_sts"] == "OK" and event["acct_id"] in self.accounts:
                sign = {"CHRG": 1, "RFND": -1}.get(event["evt_typ"], 0)
                total[key(event)] += (
                    sign * event["amt_cents"] / 100 * self.rates[event["ccy_cd"], event["evt_dt"]]
                )
        return dict(total)

    def gross_margin_pct(self, by: str | None = None) -> Groups:
        revenue, cost = (
            defaultdict[tuple[str, date], float](float),
            defaultdict[tuple[str, date], float](float),
        )
        for line in self.lines:
            revenue[line["acct_id"], line["svc_mth"]] += (
                line["amt_cents"] / 100 * self.rates[line["ccy_cd"], line["svc_mth"]]
            )
        for day in self.usage:
            cost[day["acct_id"], day["usg_dt"].replace(day=1)] += float(day["infra_cst_usd"])
        key = self.group(by)
        earned, spent = defaultdict[str | None, float](float), defaultdict[str | None, float](float)
        for (account, month), amount in revenue.items():
            if account in self.accounts and month >= date(2026, 6, 1):
                group = key({"acct_id": account})
                earned[group] += amount
                spent[group] += cost.get((account, month), 0.0)
        return {group: 100 * (earned[group] - spent[group]) / earned[group] for group in earned}

    def cac_payback_months(self, by: str | None = None, months: int = 6, margin: float = 80) -> Groups:
        start = months_before(AS_OF, months)
        spend = sum(
            row["spnd_amt_cents"] / 100 * self.rates[row["ccy_cd"], row["spnd_mth"]]
            for row in self.spend
            if start < row["spnd_mth"] <= AS_OF
        )
        won = sum(
            self._monthly(sub, AS_OF)
            for sub in self._live(AS_OF)
            if sub["acct_id"] in self.accounts and start < self.accounts[sub["acct_id"]]["crt_dt"] <= AS_OF
        )
        return {"": spend / (won * margin / 100)}

    def active_seats_by_tier(self, by: str | None = "plan_tier") -> Groups:
        key, total = self.group(by), defaultdict[str | None, float](float)
        for sub in self._live(AS_OF):
            if sub["acct_id"] in self.accounts:
                total[key(sub)] += sub["seat_qty"]
        return dict(total)


class HospitalOracle:
    """Riverside International Hospital."""

    def __init__(self, data: Dataset, tenant_id: str) -> None:
        def rows(table: str) -> list[Row]:
            return list(data[table].dicts(tenant_id))

        self.patients = {row["pat_id"]: row for row in rows("his_pat_mstr") if row["is_test_pat"] == 0}
        self.departments = {row["dept_id"]: row for row in rows("his_dept_ward")}
        self.all_encounters = {row["enc_id"]: row for row in rows("his_enc_hdr")}
        self.encounters = {
            key: row
            for key, row in self.all_encounters.items()
            if row["enc_sts"] not in ("CNCL", "NOSH") and row["pat_id"] in self.patients
        }
        self.census = rows("his_bed_census_dly")
        self.triage = rows("his_er_triage_log")
        self.claims = rows("his_clm_hdr")
        self.charges = rows("his_proc_chg")
        self.links = rows("his_readm_lnk")

    def group(self, name: str | None) -> Key:
        """What a KPI dimension means, for an encounter."""
        if name is None:
            return lambda row: ""
        if name == "department":
            return lambda row: str(self.departments[row["dept_id"]]["dept_nm"])
        if name == "age_group":
            return lambda row: str(self.patients[row["pat_id"]]["age_grp_cd"])
        return lambda row: str(row[{"payer_class": "pay_cls_cd", "encounter_type": "enc_typ"}[name]])

    def _stays(self) -> list[Row]:
        return [e for e in self.encounters.values() if e["enc_typ"] == "IP" and e["enc_sts"] == "DSCH"]

    def average_length_of_stay_days(self, by: str | None = None) -> Groups:
        key, found = self.group(by), defaultdict[str | None, list[float]](list)
        for stay in self._stays():
            found[key(stay)].append((stay["dsch_ts"] - stay["adm_ts"]).total_seconds() / 86_400)
        return {group: sum(values) / len(values) for group, values in found.items()}

    def readmission_rate_30d_pct(self, by: str | None = None, window: int = 30) -> Groups:
        returned = {
            link["idx_enc_id"]
            for link in self.links
            if link["is_planned_readm"] == 0
            and 1 <= link["gap_days"] <= window
            and self.all_encounters[link["readm_enc_id"]]["enc_sts"] != "CNCL"
        }
        closed = datetime(AS_OF.year, AS_OF.month, AS_OF.day) - timedelta(days=window)
        key, all_, back = self.group(by), defaultdict[str | None, int](int), defaultdict[str | None, int](int)
        for stay in self._stays():
            if stay["dsch_disp_cd"] != "EXP" and stay["dsch_ts"] < closed:
                all_[key(stay)] += 1
                back[key(stay)] += stay["enc_id"] in returned
        return {group: 100 * back[group] / all_[group] for group in all_}

    def bed_occupancy_rate_pct(self, by: str | None = None) -> Groups:
        key = self.group(by)
        occupied, beds = defaultdict[str | None, int](int), defaultdict[str | None, int](int)
        for count in self.census:
            ward = self.departments[count["dept_id"]]
            if count["snap_cd"] == "MN" and ward["is_actv"] == 1:
                occupied[key(count)] += count["occ_bed_cnt"]
                beds[key(count)] += ward["lic_bed_cnt"]
        return {group: 100 * occupied[group] / beds[group] for group in beds if beds[group]}

    def er_wait_time_p95_min(self, by: str | None = None) -> Groups:
        waits = defaultdict[str | None, list[float]](list)
        for visit in self.triage:
            encounter = self.encounters.get(visit["enc_id"])
            if encounter is None or visit["prov_seen_ts"] is None:
                continue
            group = str(visit["acuity_lvl"]) if by == "acuity" else self.group(by)(encounter)
            waits[group].append((visit["prov_seen_ts"] - visit["arr_ts"]).total_seconds() / 60)
        return {group: percentile(values, 0.95) for group, values in waits.items()}

    def claim_denial_rate_pct(self, by: str | None = None) -> Groups:
        latest: dict[str, Row] = {}
        for claim in self.claims:
            if claim["clm_id"] not in latest or claim["clm_ver_num"] > latest[claim["clm_id"]]["clm_ver_num"]:
                latest[claim["clm_id"]] = claim
        decided, denied = defaultdict[str | None, int](int), defaultdict[str | None, int](int)
        for claim in latest.values():
            encounter = self.encounters.get(claim["enc_id"])
            if encounter is None or claim["clm_sts"] not in ("PAID", "DENY"):
                continue
            group = str(claim["payer_cd"]) if by == "payer" else self.group(by)(encounter)
            decided[group] += 1
            denied[group] += claim["clm_sts"] == "DENY"
        return {group: 100 * denied[group] / decided[group] for group in decided}

    def net_revenue_per_encounter_usd(self, by: str | None = None) -> Groups:
        key = self.group(by)
        net, charged = defaultdict[str | None, float](float), defaultdict[str | None, set[str]](set)
        for line in self.charges:
            encounter = self.encounters.get(line["enc_id"])
            if encounter is not None and line["chg_sts"] == "POST":
                net[key(encounter)] += float(line["gross_chg_amt"]) - float(line["cntr_adj_amt"])
                charged[key(encounter)].add(line["enc_id"])
        return {group: net[group] / len(charged[group]) for group in net}

    def encounter_volume_by_dept(self, by: str | None = "department") -> Groups:
        key, total = self.group(by), defaultdict[str | None, float](float)
        for encounter in self.encounters.values():
            total[key(encounter)] += 1
        return dict(total)

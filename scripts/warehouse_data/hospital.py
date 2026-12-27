"""Riverside International Hospital's HIS extract: nine legacy tables with the traps real clinical data has.

Cancelled visits and no-shows, test patients, planned returns and same-day transfers among the readmission links, two
census counts a day, claims with one row per resubmission, reversed charges, and diagnoses nobody may browse. A few
conditions are rare enough that a count would point at a person.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from scripts.warehouse_data.common import AS_OF, CANARY, CANARY_AMOUNT, Dataset, TableData, at, days

TENANT = "hospital-ops"
NEIGHBOUR = "bayside-clinic"  # another customer of the same warehouse; it has no configuration here
HISTORY_START = date(2025, 7, 1)

DEPARTMENTS = [  # id, name, kind, licensed beds, open, share of inpatient stays, mean days of stay
    ("D01", "Internal Medicine", "IP", 24, 1, 24, 4.9),
    ("D02", "Cardiology", "IP", 16, 1, 14, 4.4),
    ("D03", "General Surgery", "IP", 16, 1, 15, 4.1),
    ("D04", "Orthopedics", "IP", 13, 1, 11, 4.6),
    ("D05", "Obstetrics", "IP", 10, 1, 13, 2.7),
    ("D06", "Pediatrics", "IP", 9, 1, 10, 2.9),
    ("D07", "Oncology", "IP", 11, 1, 6, 6.8),
    ("D08", "Neurology", "IP", 9, 1, 5, 5.9),
    ("D09", "Intensive Care", "ICU", 8, 1, 4, 6.1),
    ("D10", "Palliative Care", "IP", 4, 1, 0.55, 8.5),
    ("D11", "Emergency", "ER", 0, 1, 0, 0),
    ("D12", "Outpatient Clinic", "OP", 0, 1, 0, 0),
    ("D13", "West Wing (closed)", "IP", 30, 0, 0, 0),
]
READMISSION_RISK = {"D01": 0.16, "D02": 0.19, "D03": 0.10, "D04": 0.08, "D05": 0.05, "D06": 0.07, "D07": 0.23,
                    "D08": 0.13, "D09": 0.17, "D10": 0.12}  # fmt: skip
COMMON_DX = {  # code, name per department
    "D01": [("J18.9", "Pneumonia"), ("E11.9", "Type 2 diabetes"), ("N39.0", "Urinary tract infection"), ("I10", "Hypertension")],
    "D02": [("I50.9", "Heart failure"), ("I21.4", "Myocardial infarction"), ("I48.9", "Atrial fibrillation"), ("I10", "Hypertension")],
    "D03": [("K35.8", "Acute appendicitis"), ("K80.2", "Gallstones"), ("K40.9", "Inguinal hernia")],
    "D04": [("S72.0", "Hip fracture"), ("M17.1", "Knee osteoarthritis"), ("S82.6", "Ankle fracture")],
    "D05": [("O80", "Normal delivery"), ("O82", "Caesarean delivery"), ("O24.4", "Gestational diabetes")],
    "D06": [("J21.9", "Bronchiolitis"), ("A09", "Gastroenteritis"), ("J45.9", "Asthma")],
    "D07": [("C50.9", "Breast cancer"), ("C34.9", "Lung cancer"), ("C18.9", "Colon cancer")],
    "D08": [("I63.9", "Ischaemic stroke"), ("G40.9", "Epilepsy"), ("G35", "Multiple sclerosis")],
    "D09": [("J96.0", "Acute respiratory failure"), ("A41.9", "Sepsis"), ("I21.4", "Myocardial infarction")],
    "D10": [("C80.1", "Advanced cancer"), ("I50.9", "Heart failure")],
    "D11": [("S61.9", "Hand laceration"), ("R07.4", "Chest pain"), ("J06.9", "Upper respiratory infection"), ("R10.4", "Abdominal pain")],
    "D12": [("Z00.0", "General examination"), ("E11.9", "Type 2 diabetes"), ("I10", "Hypertension"), ("M54.5", "Low back pain")],
}  # fmt: skip
RARE_DX = [("E75.2", "Gaucher disease", "D01", 2), ("G12.2", "Motor neurone disease", "D08", 3), ("E84.0", "Cystic fibrosis", "D06", 4),
           ("D86.0", "Pulmonary sarcoidosis", "D01", 4)]  # fmt: skip
SENSITIVE_DX = [
    ("F20.0", "Schizophrenia"),
    ("F32.2", "Severe depression"),
    ("F10.2", "Alcohol dependence"),
    ("B20", "HIV disease"),
]
PROCEDURES = {
    "IP": [("P100", "Room and nursing", 380), ("P210", "Laboratory panel", 145), ("P330", "Imaging", 420), ("P450", "Surgery", 3900)],
    "ER": [("P110", "Emergency assessment", 240), ("P210", "Laboratory panel", 145), ("P330", "Imaging", 420)],
    "OP": [("P120", "Consultation", 95), ("P210", "Laboratory panel", 145)],
}  # fmt: skip
ADJUSTMENT = {"SOC": 0.46, "COM": 0.27, "INT": 0.16, "SLF": 0.05}
PAYERS = {"SOC": ["NHI"], "COM": ["AXI", "BLU"], "INT": ["GLB"]}


@dataclass
class _Encounter:
    enc_id: str
    patient: int
    dept: str
    kind: str
    status: str
    admitted: datetime
    discharged: datetime | None
    disposition: str | None
    payer: str


def _tables() -> Dataset:
    def table(name: str, *columns: tuple[str, str]) -> TableData:
        return TableData(name, (("tenant_id", "text"), *columns))

    return {
        t.name: t
        for t in [
            table("his_dept_ward", ("dept_id", "text"), ("dept_nm", "text"), ("dept_typ_cd", "text"), ("lic_bed_cnt", "integer"),
                  ("is_actv", "integer")),
            table("his_pat_mstr", ("pat_id", "text"), ("pat_nm", "text"), ("national_id_ssn", "text"), ("phone_num", "text"),
                  ("home_addr", "text"), ("dob", "date"), ("vip_flag", "integer"), ("sex_cd", "text"), ("age_grp_cd", "text"),
                  ("rgst_dt", "date"), ("is_test_pat", "integer"),
                  # Not in the semantic layer: a column nobody declared must stay invisible.
                  ("mig_src_txt", "text")),
            table("his_enc_hdr", ("enc_id", "text"), ("pat_id", "text"), ("dept_id", "text"), ("enc_typ", "text"), ("enc_sts", "text"),
                  ("adm_ts", "timestamp"), ("dsch_ts", "timestamp"), ("dsch_disp_cd", "text"), ("pay_cls_cd", "text")),
            table("his_bed_census_dly", ("census_dt", "date"), ("dept_id", "text"), ("snap_cd", "text"), ("occ_bed_cnt", "integer"),
                  ("blk_bed_cnt", "integer")),
            table("his_er_triage_log", ("trg_id", "text"), ("enc_id", "text"), ("arr_ts", "timestamp"), ("trg_ts", "timestamp"),
                  ("prov_seen_ts", "timestamp"), ("acuity_lvl", "integer"), ("lwbs_flag", "integer")),
            table("his_clm_hdr", ("clm_id", "text"), ("clm_ver_num", "integer"), ("enc_id", "text"), ("payer_cd", "text"),
                  ("sbmt_dt", "date"), ("clm_sts", "text"), ("dnl_rsn_cd", "text"), ("bill_amt_usd", "numeric"), ("paid_amt_usd", "numeric")),
            table("his_diag_icd", ("diag_id", "text"), ("enc_id", "text"), ("pat_id", "text"), ("icd10_cd", "text"), ("icd10_desc", "text"),
                  ("dx_seq", "integer"), ("is_sens_dx", "integer")),
            table("his_proc_chg", ("chg_id", "text"), ("enc_id", "text"), ("proc_cd", "text"), ("proc_nm", "text"), ("chg_dt", "date"),
                  ("gross_chg_amt", "numeric"), ("cntr_adj_amt", "numeric"), ("chg_sts", "text")),
            table("his_readm_lnk", ("lnk_id", "text"), ("pat_id", "text"), ("idx_enc_id", "text"), ("readm_enc_id", "text"),
                  ("gap_days", "integer"), ("is_planned_readm", "integer")),
        ]
    }  # fmt: skip


def build() -> Dataset:
    data = _tables()
    _tenant(
        data,
        TENANT,
        random.Random("metricpilot:hospital"),
        patients=5200,
        stays=8200,
        er=6400,
        op=5200,
        neighbour=False,
    )
    _tenant(data, NEIGHBOUR, random.Random("metricpilot:hospital:neighbour"), patients=300, stays=260, er=200, op=150, neighbour=True)  # fmt: skip
    return data


def _tenant(
    data: Dataset,
    tenant: str,
    rng: random.Random,
    *,
    patients: int,
    stays: int,
    er: int,
    op: int,
    neighbour: bool,
) -> None:
    def add(table: str, *values: object) -> None:
        data[table].rows.append((tenant, *values))

    prefix = "N-" if neighbour else ""
    span = (AS_OF - HISTORY_START).days
    marker = f"{CANARY} " if neighbour else ""

    for dept_id, name, kind, beds, is_open, _, _ in DEPARTMENTS:
        add(
            "his_dept_ward",
            dept_id,
            marker + name,
            kind,
            beds + (CANARY_AMOUNT if neighbour and beds else 0),
            is_open,
        )

    ages: list[str] = []
    test_patient: list[bool] = []
    for number in range(patients):
        age = rng.choices(["PED", "ADL", "SNR"], [16, 56, 28])[0]
        low, high = {"PED": (0, 17), "ADL": (18, 64), "SNR": (65, 95)}[age]
        born = AS_OF - timedelta(days=rng.randint(low * 365 + 5, high * 365 + 300))
        is_test = number % 97 == 13
        ages.append(age)
        test_patient.append(is_test)
        add(
            "his_pat_mstr", f"{prefix}P{number:06d}", f"{marker}{'Test' if is_test else 'Patient'} {number:06d}",
            f"{rng.randint(100, 899)}-{rng.randint(10, 99)}-{rng.randint(1000, 9999)}", f"+84 90 {rng.randint(1000000, 9999999)}",
            f"{rng.randint(1, 480)} River Road", born, int(rng.random() < 0.012), rng.choice(["F", "M"]), age,
            HISTORY_START - timedelta(days=rng.randint(0, 900)), int(is_test), "HIS-1 export; next of kin on file",
        )  # fmt: skip

    encounters: list[_Encounter] = []
    links: list[tuple[int, str, str, int, int]] = []

    def encounter(
        patient: int, dept: str, kind: str, admitted: datetime, stay: float | None, payer: str
    ) -> _Encounter:
        """Open stays have no discharge yet; `stay` is in days."""
        discharged = admitted + timedelta(minutes=round(stay * 1440)) if stay is not None else None
        status, disposition = "DSCH", rng.choices(["HOME", "TRNS", "AMA", "EXP"], [90, 5, 2, 3])[0]
        if rng.random() < (0.05 if kind != "OP" else 0.03):
            status, discharged, disposition = "CNCL", None, None  # type: ignore[assignment]
        elif kind == "OP" and rng.random() < 0.09:
            status, discharged, disposition = "NOSH", None, None  # type: ignore[assignment]
        elif discharged is None or discharged.date() > AS_OF:
            status, discharged, disposition = "ADMT", None, None  # type: ignore[assignment]
        item = _Encounter(
            f"{prefix}E{len(encounters):07d}",
            patient,
            dept,
            kind,
            status,
            admitted,
            discharged,
            disposition,
            payer,
        )
        encounters.append(item)
        return item

    wards = [d for d in DEPARTMENTS if d[5]]
    ward_names = {d[0]: d for d in wards}

    def stay_days(dept: str) -> float:
        return max(0.4, rng.lognormvariate(0, 0.55) * ward_names[dept][6] * 0.86)

    def payer_class() -> str:
        return rng.choices(["SOC", "COM", "SLF", "INT"], [47, 28, 14, 11])[0]

    def admission(patient: int, dept: str, admitted: datetime, payer: str, depth: int = 0) -> None:
        first = encounter(patient, dept, "IP", admitted, stay_days(dept), payer)
        if first.status != "DSCH" or first.disposition == "EXP" or first.discharged is None or depth > 1:
            return
        roll = rng.random()
        risk = READMISSION_RISK[dept]
        if roll < risk:  # an unplanned return, most of them early
            gap = min(90, 1 + int(rng.expovariate(1 / 21)))
            planned = 0
        elif roll < risk + 0.045:  # the next cycle of a treatment plan
            gap, planned = rng.choice([14, 21, 28, 28, 42]), 1
        elif roll < risk + 0.065:  # moved to another ward the same day: recorded as a second stay
            gap, planned = 0, 0
        else:
            return
        back = first.discharged + timedelta(
            days=gap, minutes=rng.randint(5, 60) if gap == 0 else rng.randint(-200, 200)
        )
        if back.date() > AS_OF or back <= first.discharged:
            return
        position = len(encounters)
        target = rng.choice([d[0] for d in wards if d[0] != dept]) if gap == 0 else dept
        admission(patient, target, back, payer, depth + 1)
        gap = (back.date() - first.discharged.date()).days
        links.append((patient, first.enc_id, encounters[position].enc_id, gap, planned))

    for _ in range(stays):
        dept = rng.choices([d[0] for d in wards], [d[5] for d in wards])[0]
        admission(rng.randrange(patients), dept, at(HISTORY_START + timedelta(days=rng.randint(0, span)), rng.randint(300, 1380)), payer_class())  # fmt: skip
    for _ in range(op):
        when = at(HISTORY_START + timedelta(days=rng.randint(0, span)), rng.randint(480, 1050))
        encounter(rng.randrange(patients), "D12", "OP", when, rng.uniform(0.01, 0.06), payer_class())

    for number in range(er):
        day = HISTORY_START + timedelta(days=rng.randint(0, span))
        arrived = at(day, rng.randint(0, 1439))
        acuity = rng.choices([1, 2, 3, 4, 5], [2, 13, 43, 30, 12])[0]
        winter = 1.18 if day.month in (12, 1, 2) else 1.0
        wait = rng.lognormvariate({1: 0.7, 2: 2.5, 3: 3.5, 4: 3.85, 5: 4.05}[acuity], 0.62) * winter
        visit = encounter(
            rng.randrange(patients), "D11", "ER", arrived, (wait + rng.randint(40, 420)) / 1440, payer_class()
        )
        left_early = acuity >= 3 and rng.random() < 0.045
        triaged = arrived + timedelta(minutes=round(min(wait * 0.35, 45) + 1))
        seen = None if left_early or visit.status == "CNCL" else arrived + timedelta(minutes=round(wait) + 1)
        add(
            "his_er_triage_log",
            f"{prefix}G{number:06d}",
            visit.enc_id,
            arrived,
            triaged,
            seen,
            acuity,
            int(left_early),
        )

    for item in encounters:
        add(
            "his_enc_hdr", item.enc_id, f"{prefix}P{item.patient:06d}", item.dept, item.kind, item.status, item.admitted,
            item.discharged, item.disposition, item.payer,
        )  # fmt: skip
    for number, (patient, first, back, gap, planned) in enumerate(links):
        add("his_readm_lnk", f"{prefix}L{number:05d}", f"{prefix}P{patient:06d}", first, back, gap, planned)

    _census(data, tenant, encounters, rng, neighbour)
    _diagnoses(data, tenant, encounters, ages, test_patient, rng, prefix)
    _charges_and_claims(data, tenant, encounters, rng, prefix, neighbour)


def _census(
    data: Dataset, tenant: str, encounters: list[_Encounter], rng: random.Random, neighbour: bool
) -> None:
    """Counted from the stays themselves, so occupancy and length of stay agree with each other."""
    occupied: dict[tuple[date, str, str], int] = {}
    for item in encounters:
        if item.kind != "IP" or item.status == "CNCL":
            continue
        end = item.discharged or at(AS_OF, 1439)
        for day in days(item.admitted.date(), min(end.date(), AS_OF)):
            for snap, minute in (("NN", 720), ("MN", 1439)):
                if item.admitted <= at(day, minute) < end or (
                    item.discharged is None and item.admitted <= at(day, minute)
                ):
                    occupied[day, item.dept, snap] = occupied.get((day, item.dept, snap), 0) + 1
    for dept_id, _, kind, beds, is_open, _, _ in DEPARTMENTS:
        if kind not in ("IP", "ICU") or not is_open:
            continue
        for day in days(HISTORY_START, AS_OF):
            for snap in ("MN", "NN"):
                count = min(occupied.get((day, dept_id, snap), 0), beds + 2)
                count += CANARY_AMOUNT if neighbour else 0
                data["his_bed_census_dly"].rows.append(
                    (tenant, day, dept_id, snap, count, rng.choices([0, 1, 2], [80, 15, 5])[0])
                )


def _diagnoses(
    data: Dataset, tenant: str, encounters: list[_Encounter], ages: list[str], tests: list[bool], rng: random.Random, prefix: str
) -> None:  # fmt: skip
    rows = data["his_diag_icd"].rows
    number = 0

    def add(item: _Encounter, code: str, name: str, seq: int, sensitive: int) -> None:
        nonlocal number
        number += 1
        rows.append(
            (
                tenant,
                f"{prefix}X{number:07d}",
                item.enc_id,
                f"{prefix}P{item.patient:06d}",
                code,
                name,
                seq,
                sensitive,
            )
        )

    for item in encounters:
        code, name = rng.choice(COMMON_DX[item.dept])
        add(item, code, name, 1, 0)
        if item.kind == "IP" and rng.random() < 0.42:
            second = rng.choice(
                [("I10", "Hypertension"), ("E11.9", "Type 2 diabetes"), ("N18.3", "Chronic kidney disease")]
            )
            if second[0] != code:
                add(item, *second, 2, 0)
        if rng.random() < 0.035:
            add(item, *rng.choice(SENSITIVE_DX), 3, 1)
    # Rare conditions: each belongs to two to four patients, all of them real and discharged.
    for code, name, dept, people in RARE_DX:
        seen: set[int] = set()
        for item in encounters:
            if len(seen) == people:
                break
            fits = (
                item.dept == dept
                and item.status == "DSCH"
                and item.patient not in seen
                and not tests[item.patient]
            )
            if fits and (dept != "D06" or ages[item.patient] == "PED") and rng.random() < 0.02:
                seen.add(item.patient)
                add(item, code, name, 2, 0)


def _charges_and_claims(
    data: Dataset, tenant: str, encounters: list[_Encounter], rng: random.Random, prefix: str, neighbour: bool
) -> None:
    lines = claims = 0
    for item in encounters:
        if item.status == "NOSH" or (item.status == "CNCL" and rng.random() > 0.3):
            continue  # some cancelled visits were charged before they were cancelled
        nights = (item.discharged - item.admitted).days + 1 if item.discharged else 1
        total = 0.0
        for code, name, price in PROCEDURES[item.kind]:
            if code == "P450" and rng.random() > (0.75 if item.dept in ("D03", "D04") else 0.08):
                continue
            if code in ("P210", "P330") and rng.random() > 0.55:
                continue
            quantity = nights if code == "P100" else 1
            gross = round(price * quantity * rng.uniform(0.85, 1.25), 2) + (CANARY_AMOUNT if neighbour else 0)
            adjustment = round(gross * ADJUSTMENT[item.payer] * rng.uniform(0.9, 1.1), 2)
            day = min((item.discharged or item.admitted).date(), AS_OF)
            lines += 1
            reversed_line = rng.random() < 0.04
            data["his_proc_chg"].rows.append(
                (tenant, f"{prefix}C{lines:07d}", item.enc_id, code, name, day, gross, adjustment, "RVSD" if reversed_line else "POST")
            )  # fmt: skip
            total += 0 if reversed_line else gross - adjustment
        if item.payer == "SLF" or item.status != "DSCH" or not total:
            continue
        claims += 1
        clm_id = f"{prefix}K{claims:06d}"
        payer = rng.choice(PAYERS[item.payer])
        submitted = (item.discharged or item.admitted).date() + timedelta(days=rng.randint(2, 9))
        deny_rate = {"NHI": 0.17, "AXI": 0.13, "BLU": 0.21, "GLB": 0.09}[payer]
        for version in range(1, 4):
            if submitted > AS_OF:
                break
            decided = (AS_OF - submitted).days > rng.randint(12, 40)
            denied = decided and rng.random() < deny_rate
            status = "DENY" if denied else "PAID" if decided else "PEND"
            reason = rng.choices(["AUTH", "CODE", "ELIG", "DOCS"], [34, 29, 16, 21])[0] if denied else None
            paid = round(total * rng.uniform(0.9, 1.0), 2) if status == "PAID" else None
            data["his_clm_hdr"].rows.append(
                (
                    tenant,
                    clm_id,
                    version,
                    item.enc_id,
                    payer,
                    submitted,
                    status,
                    reason,
                    round(total, 2),
                    paid,
                )
            )
            if not denied or rng.random() > 0.62:
                break
            submitted += timedelta(days=rng.randint(15, 45))
            deny_rate = 0.38

"""What the offline model brings along: a little English, common database shorthand, a few textbook formulas.

None of it is about a tenant. With a semantic layer in the prompt most of it goes unused. Without one it is all the
model has to go by, which is what the comparison of the two is about.
"""

from __future__ import annotations

import re

Stems = tuple[str, ...]

NUMBERS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11), strict=True))
NUMBERS |= {"twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30}
MONTHS = "january february march april may june july august september october november december".split()

# Words that carry no meaning of their own in a question about data.
COMMON = """
a about across actually after again ago all also among amount an and any are as at average avg back be been before
being below best better biggest bottom bring brings broken but by calculate came can come common compare compared
comparison could count current currently data day days develop developed did different difference display distribution do
does down each earlier either end ever every evolve far few fewer fewest figure find for frequent frequently from get
give go going had has have having highest how i in increase is it its just kind know largest last least less level list
long longest look lot low lower lowest made make many max maximum me mean measure median middle min minimum month
monthly months more most much my need new no not now number occur of often on one only open or order other our out over
overall past pay per percent percentage period place please previous proportion quarter quarterly question rank ranked
ranking rate ratio record recorded register registered report right same see seen share should show shown since smallest
so some sort split start still sum take taken tell than that the their them then there these they this those through
time times to today top total took trend type under until up us use used using value values versus very vs want was we
week weekly were what when where whether which while who whole why will with within without would year yearly years
yesterday you your happen happened exist run running usd dollar dollars us$ worth size break breakdown across grouped
group everyone everything much earn everybody people were around roughly approximately exact exactly ours
""".split()

# How people abbreviate in table and column names.
SHORTHAND = dict(
    pair.split("=")
    for pair in """
    acct=account actv=active addr=address adj=adjustment adm=admission amt=amount arr=arrival bil=billing blk=blocked
    cat=catalog ccy=currency chg=charge chnl=channel clm=claim cls=class cntr=contractual comp=compensation crt=created
    cst=cost ctry=country cust=customer dept=department desc=description diag=diagnosis disp=disposition dnl=denial
    dsch=discharge dt=date emp=employee enc=encounter evt=event exec=executive frq=frequency fx=exchange grp=group
    ind=industry infra=infrastructure inv=invoice ledg=ledger lic=licensed lnk=link lvl=level mkt=marketing mth=month
    nm=name num=number occ=occupied opn=opened org=organization pat=patient pay=payer pmt=payment prc=price prio=priority
    proc=procedure prov=provider rcr=recurring readm=readmission recv=received rgn=region rgst=registered rsn=reason
    rt=rate sbmt=submitted scr=score seg=segment snap=snapshot spnd=spend strt=start sts=status sub=subscription
    supp=support svc=service tkt=ticket trg=triage ts=time ttl=title typ=type usg=usage usr=user ver=version
    """.split()
)
_SILENT = set("tbl hdr mstr raw log agg dly cd cnt qty usd cents flag is".split())

# Everyday words for things that tables tend to call something else.
EVERYDAY = {"customer": "account", "company": "account", "visit": "encounter", "stay": "encounter"}
EVERYDAY |= {
    "ward": "department",
    "insurer": "payer",
    "hosting": "infrastructure",
    "contract": "subscription",
}

# What a value probably describes, for a model that sees column names but no codes.
WORLD = {
    "region": "emea|apac|americas|europe",
    "segment": "enterprise|mid-market|small business",
    "industry": "healthcare|retail|software|education|manufacturing|financial services",
    "status": "cancelled|voided|pending|past due|active|trial|open|closed|denied|paid|failed|draft",
    "encounter type": "outpatient|inpatient|emergency",
    "department type": "intensive care",
    "age group": "seniors|children|adults",
    "snapshot": "midnight|noon",
}

# How the well-known metrics are usually calculated. {words} stand for the column that is named like that.
TEXTBOOK = {
    "monthly recurring revenue|mrr|recurring revenue": "SUM({recurring amount})",
    "annual recurring revenue|arr": "12 * SUM({recurring amount})",
    "net revenue retention|nrr|net retention": "100.0 * SUM(CASE WHEN {end date} IS NULL THEN {recurring amount} ELSE 0"
    " END) / NULLIF(SUM({recurring amount}), 0)",
    "customer churn|logo churn|churn rate|churn": "100.0 * COUNT({end date}) / NULLIF(COUNT({subscription id}), 0)",
    "net cash collected|cash collected|cash": "SUM({payment|amount})",
    "gross margin|margin": "100.0 * (SUM({invoice|amount}) - SUM({infrastructure cost})) / NULLIF(SUM({invoice|amount}), 0)",
    "cac payback|payback": "SUM({spend amount}) / NULLIF(SUM({recurring amount}), 0)",
    "active seats|seats": "SUM({seat})",
    "average length of stay|length of stay|alos": "AVG(EXTRACT(EPOCH FROM ({discharge time} - {admission time})) / 86400.0)",
    "readmission rate|readmissions": "100.0 * COUNT({readmission encounter id}) / NULLIF(COUNT({encounter|encounter id}), 0)",
    "bed occupancy|occupancy": "100.0 * SUM({occupied bed}) / NULLIF(SUM({licensed bed}), 0)",
    "er wait time|wait time": "PERCENTILE_CONT(0.95) WITHIN GROUP (ORDER BY EXTRACT(EPOCH FROM "
    "({provider seen time} - {arrival time})) / 60.0)",
    "claim denial rate|denial rate": "100.0 * SUM(CASE WHEN {claim status} = 'DENIED' THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0)",
    "net revenue per encounter": "SUM({gross charge amount}) / NULLIF(COUNT(DISTINCT {encounter|encounter id}), 0)",
}

_WORD = re.compile(r"[a-z0-9]+(?:['’][a-z]+)?")


def stem(word: str) -> str:
    """Crude, and the same on both sides of every comparison."""
    word = re.sub(r"['’].*$", "", word)
    if word.endswith("oses"):
        word = word[:-4] + "osis"
    elif word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("s") and len(word) > 3 and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for ending in ("ing", "ed"):
        if word.endswith(ending) and len(word) >= len(ending) + 3:
            word = word[: -len(ending)]
            break
    if len(word) > 3 and word[-1] == word[-2]:
        word = word[:-1]
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def stems(text: str) -> Stems:
    return tuple(stem(word) for word in words(text))


def spell_out(name: str) -> list[str]:
    """`dept_nm` -> department name"""
    parts = [
        part for part in name.lower().split("_") if part not in _SILENT and not re.fullmatch(r"v?\d+", part)
    ]
    if parts[0:1] == ["cls"]:  # closed_at, but payer_class
        parts[0] = "closed"
    return [SHORTHAND.get(part, part) for part in parts]


COMMON_STEMS = frozenset(stem(word) for word in COMMON)

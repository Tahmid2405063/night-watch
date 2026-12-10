"""Natural-language rule compiler and condition evaluator."""
from __future__ import annotations

import copy
import hashlib
import re
from typing import Any

from .common import MISSING, keytext

FEATURES = [
    (r"(?:full )?minutes? (?:that have )?passed since (?:the customer'?s )?last sim swap|minutes? since (?:the customer'?s )?last sim swap|sim (?:was )?swapped (\d+|\w+) minutes? ago", "f.mins_since_sim_swap", "minutes"),
    (r"number of failed logins? (?:in|during) the (\d+) minutes? before", "f.failed_logins_{n}m", "count"),
    (r"(?:failed to )?log in (\d+) or more times? in the (\d+) minutes? before", "f.failed_logins_{w}m", "count_pair"),
    (r"number of outgoing payments? .*? in the (\d+) minutes? before", "f.out_count_{n}m", "count"),
    (r"account has already (?:sent|made) (\d+) or more outgoing payments?.*? in the (\d+) minutes? before", "f.out_count_{w}m", "count_pair"),
    (r"(?:the )?amount", "event.amount", "amount"),
    (r"(?:this is|it is|transfer is) (?:a )?transfer to a payee (?:the customer has )?never paid before|payee (?:is )?new|never paid (?:this )?payee before", "counterparty.is_new", "isnew"),
    (r"(?:the )?customer'?s segment", "customer.segment", "segment"),
    (r"(?:the )?customer'?s age band", "customer.age_band", "age"),
    (r"(?:days since|account age in days)", "customer.account_age_days", "days"),
    (r"(?:the )?customer'?s usual (?:city|district)", "customer.home_geo", "text"),
    (r"(?:the )?event'?s (?:city|district|location)", "event.geo", "text"),
    (r"(?:the )?transfer rail", "event.rail", "text"),
    (r"(?:the )?customer'?s memo", "event.memo", "text"),
    (r"(?:the )?merchant'?s (?:category|sells)", "event.merchant.category", "text"),
    (r"(?:the )?merchant'?s country", "event.merchant.country", "text"),
    (r"(?:the )?card entry mode", "event.entry_mode", "text"),
    (r"(?:the )?biller category|(?:the )?kind of bill", "event.biller_category", "text"),
    (r"(?:the )?mfs agent", "event.agent_id", "text"),
    (r"(?:the )?device used", "event.device_id", "text"),
    (r"(?:the )?customer'?s account age", "customer.account_age_days", "days"),
    (r"(?:the )?customer has (?:been )?active", "customer.last_active_days", "days"),
    (r"(?:the )?customer'?s average monthly outgoing amount", "customer.avg_monthly_out", "amount"),
    (r"(?:the )?customer'?s login (?:was )?successful", "event.success", "bool"),
    (r"(?:the )?number of different(?: customers| accounts)? (?:who|that) .*? payee.*? in the (\d+) minutes? before", "f.payee_senders_{n}m", "count"),
    (r"number of earlier bill payments? .*? in the (\d+) minutes? before", "f.bill_count_{n}m", "count"),
    (r"number of earlier card payments? .*? in the (\d+) minutes? before", "f.card_count_{n}m", "count"),
    (r"number of earlier failed logins? .*? in the (\d+) minutes? before", "f.failed_logins_{n}m", "count"),
    (r"(?:the )?number of outgoing payments?", "f.out_count_{n}m", "count"),
]


ALIASES = {
    "customer.segment": ["segment", "customer segment"],
    "customer.age_band": ["age band", "age"],
    "customer.account_age_days": ["account age", "account opened"],
    "customer.last_active_days": ["last active", "last activity"],
    "customer.avg_monthly_out": ["average monthly out", "avg monthly out"],
    "customer.home_geo": ["usual city", "home city", "home district", "usual district"],
    "event.geo": ["location", "event city", "event district", "from a place"],
    "event.device_id": ["device", "device used"],
    "event.rail": ["rail"], "event.memo": ["memo"],
    "event.amount": ["amount", "taka"],
    "event.success": ["login succeeded", "login successful", "login worked"],
}


def _value(text: str, typ: str) -> Any:
    text = text.strip()
    if typ in ("int", "number"):
        m = re.search(r"-?\d+", text)
        return int(m.group()) if m else MISSING
    if typ == "bool":
        if re.search(r"\b(true|yes|successful|succeeded)\b", text, re.I): return True
        if re.search(r"\b(false|no|failed|unsuccessful)\b", text, re.I): return False
    if text.startswith('"') and text.endswith('"'):
        return text[1:-1]
    enums = {
        "elderly customers": "ELDERLY", "salaried customers": "SALARIED",
        "students": "STUDENT", "business customers": "BUSINESS",
        "expat family": "EXPAT_FAMILY", "general customers": "GENERAL",
        "online": "ONLINE", "at a point of sale": "POS", "pos": "POS",
        "card payment": "CARD_TXN", "transfer": "TRANSFER",
        "mfs cash-out": "MFS_CASHOUT", "bill payment": "BILL_PAY",
        "sent by npsb": "NPSB", "sent by beftn": "BEFTN",
        "sent by rtgs": "RTGS", "internal": "INTERNAL",
        "fraud": "FRAUD", "legit": "LEGIT", "legitimate": "LEGIT",
        "elderly": "ELDERLY", "salaried": "SALARIED", "student": "STUDENT",
        "business": "BUSINESS", "expat_family": "EXPAT_FAMILY", "general": "GENERAL",
        "aged 60 or more": "60+", "age 60 or more": "60+", "aged 60+": "60+",
        "aged 18 to 25": "18-25", "aged 18-25": "18-25", "aged 26 to 35": "26-35",
        "aged 26-35": "26-35", "aged 36 to 45": "36-45", "aged 36-45": "36-45",
        "aged 46 to 59": "46-59", "aged 46-59": "46-59",
        "60 or more": "60+", "60+": "60+", "18 to 25": "18-25",
        "26 to 35": "26-35", "36 to 45": "36-45", "46 to 59": "46-59",
    }
    return enums.get(text.casefold(), text)


def _fact_path(clause: str) -> tuple[str, Any, str] | None:
    c = clause.strip(" ,.;:")
    low = c.casefold()
    # Text-value comparisons must retain exact quoted content.
    quoted = re.search(r'"([^"]*)"', c)
    qv = quoted.group(1) if quoted else None
    # windowed features
    m = re.search(r"(\d+) minutes? (?:before|preceding|prior to|leading up to|in the last)", low)
    window = int(m.group(1)) if m else None
    if "same device" in low and ("failed login" in low or "failed to log in" in low) and "30" in low:
        return "f.dev_fail_30m",None,"number"
    if "device" in low and ("transfer" in low or "cash-out" in low or "cash out" in low) and ("10000" in low or "10,000" in low) and "60" in low:
        return "f.dev_big_60m",None,"number"
    if "different" in low and "customer" in low and "same device" in low and "60" in low:
        return "f.dev_people_60m",None,"number"
    if "sum" in low and ("transfer" in low or "login" in low) and "customer" in low and "60" in low:
        return "f.cust_amt_60m",None,"number"
    if "minutes" in low and "since" in low:
        if "failed login" in low:return "f.mins_since_fail",None,"number"
        if "successful login" in low or "login that succeeded" in low:return "f.mins_since_login",None,"number"
        if "outgoing payment" in low:return "f.mins_since_out",None,"number"
        if "password reset" in low:return "f.mins_since_reset",None,"number"
        if "device change" in low:return "f.mins_since_device_change",None,"number"
        if "sim swap" in low:return "f.mins_since_sim_swap",None,"number"
    if ("latest" in low or "most recent" in low) and "password reset" in low and ("method" in low or "how" in low):
        return "f.last_reset_method",None,"string"
    if ("latest" in low or "most recent" in low) and "device change" in low and ("new device" in low or "device id" in low):
        return "f.new_device",None,"string"
    if "latest" in low and "memo" in low and ("cash-out" in low or "cash out" in low):
        return "f.last_out_memo",None,"string"
    if "latest" in low and "memo" in low and "transfer" in low:
        return "f.last_memo",None,"string"
    if "different" in low and "payee" in low and ("sender" in low or "sending account" in low) and "60" in low:
        if any(phrase in low for phrase in ("current event also counts","this event also counts","current transfer also counts","this transfer also counts","including this transfer","including the current event")):
            return "f.senders_to_cp_60m",None,"number"
        return "f.payers_60m",None,"number"
    # Exact keyword-table feature phrases. These mappings take precedence over
    # the implementation's older/internal phrase names.
    if "different" in low and "agent" in low and "90" in low:
        return "f.agents_90m", None, "number"
    if "bill payment" in low or "bill payments" in low:
        if "20" in low:return "f.bills_20m",None,"number"
    if "card payment" in low or "card payments" in low:
        if "largest" in low:
            if "120" in low:return "f.card_max_120m",None,"number"
            if "30" in low:return "f.card_max_30m",None,"number"
        if "at most 100" in low or "no more than 100" in low:
            return "f.small_card_10m",None,"number"
        if re.search(r"\b5 minutes\b",low):return "f.card_cnt_5m",None,"number"
        if re.search(r"\b10 minutes\b",low):return "f.card_count_10m",None,"number"
        if re.search(r"\b15 minutes\b",low):return "f.card_txn_15m",None,"number"
        if re.search(r"\b30 minutes\b",low):return "f.card_30m",None,"number"
    if "mfs cash-out" in low:
        if "largest" in low and "45" in low:return "f.cash_max_45m",None,"number"
        if "60 minutes" in low and "customer" in low:return "f.cash_count_60m",None,"number"
        if "10 minutes" in low:return "f.cashouts_10m",None,"number"
        if "agent" in low and "different" in low and "90" in low:return "f.agents_90m",None,"number"
    if "number of outgoing payments" in low:
        if "60" in low:return "f.out_cnt_60m",None,"number"
        for n in (10,15,20,25,30):
            if str(n) in low:return f"f.out_count_{n}m",None,"number"
    if "sum" in low and "outgoing" in low:
        if "current event" in low and "30" in low:return "f.out_sum_30m_inc",None,"number"
        for n in (15,30,60,90):
            if str(n) in low:return f"f.out_sum_{n}m",None,"number"
    if "sum" in low and "transfer" in low and "90" in low and ("new payee" in low or "never paid" in low or "first seen" in low):
        return "f.out_new_sum_90m",None,"number"
    if "failed login" in low or "failed to log in" in low:
        for n in (20,25,30,45,60):
            if str(n) in low:return ("f.failed_25m" if n==25 else f"f.failed_logins_{n}m"),None,"number"
    if "different" in low and "device" in low and "login" in low and "60" in low:
        return "f.devices_60m",None,"number"
    if "transfer" in low and "payee" in low and "different" in low and "account" in low:
        if "30" in low:return "f.cp_senders_30m",None,"number"
        if "60" in low:
            if any(phrase in low for phrase in ("current event also counts","this event also counts","current transfer also counts","this transfer also counts","including this transfer","including the current event")):
                return "f.senders_to_cp_60m",None,"number"
            return "f.payers_60m",None,"number"
        if "15" in low:return "f.senders_15m",None,"number"
    if "number" in low and "different" in low and "payee" in low and "sender" in low:
        if "30" in low:return "f.cp_senders_30m",None,"number"
        if "60" in low:return "f.senders_to_cp_60m",None,"number"
    if "number" in low and "different" in low and "account" in low and "payee" in low:
        if "15" in low:return "f.senders_15m",None,"number"
        if "60" in low:
            if any(phrase in low for phrase in ("current event also counts","this event also counts","current transfer also counts","this transfer also counts","including this transfer","including the current event")):
                return "f.senders_to_cp_60m",None,"number"
            return "f.payers_60m",None,"number"
    if "sum" in low and ("transfer" in low or "logins" in low) and "same customer" in low and "60" in low:
        return "f.cust_amt_60m",None,"number"
    if "largest" in low and "transfer" in low and "60" in low:
        return "f.tr_max_60m",None,"number"
    if "latest earlier" in low or ("latest" in low and "memo" in low):
        if "cash-out" in low or "cash out" in low:
            return "f.last_out_memo",None,"string"
        if "transfer" in low:
            return "f.last_memo",None,"string"
    # Published built-in facts.
    if "could still spend" in low or "available balance" in low or "account balance" in low:
        return "account.balance", None, "number"
    if "amount as a percentage" in low or "amount pct" in low or ("amount" in low and "monthly" in low and "average" in low):
        return "txn.amount_pct_of_monthly_avg", None, "number"
    if "hour" in low and ("dhaka" in low or "clock" in low):
        return "txn.hour", None, "number"
    if "usual city" in low and any(w in low for w in ("same", "matches", "match", "equals")):
        return "txn.geo_is_home", None, "bool"
    if "confirmed this payee" in low or "payee is a confirmed fraudster" in low:
        return "counterparty.confirmed_fraud", None, "bool"
    if "days ago" in low and "first paid" in low and "payee" in low:
        return "counterparty.first_seen_days", None, "number"
    if "date" in low and "first paid" in low and "payee" in low:
        return "event.counterparty.first_seen", qv, "string"
    if "last added this payee" in low or ("beneficiary" in low and "minutes" in low and "payee" in low):
        return "counterparty.mins_since_beneficiary_add", None, "number"
    # The table-defined aggregates use a small set of approved time windows.
    if window is not None:
        if "card payment" in low and ("at most 100" in low or "no more than 100" in low):
            return ("f.small_card_10m" if window==10 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "bill payment" in low and ("earlier" in low or "previous" in low):
            return ("f.bills_20m" if window==20 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "card payment" in low and ("earlier" in low or "previous" in low):
            names={5:"f.card_cnt_5m",10:"f.card_count_10m",15:"f.card_txn_15m",30:"f.card_30m"}
            return (names.get(window) or f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "card payment" in low and "largest" in low:
            names={30:"f.card_max_30m",120:"f.card_max_120m"}
            return (names.get(window) or f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "cash-out" in low or "cash out" in low:
            if "largest" in low or "largest amount" in low:
                return ("f.cash_max_45m" if window==45 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
            if "different" in low and ("location" in low or "agent" in low):
                return ("f.agents_90m" if window==90 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
            if "count" in low or "number" in low:
                if window==10:return "f.cashouts_10m",None,"number"
                if window==60 and "customer" in low:return "f.cash_count_60m",None,"number"
                return f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}",None,"number"
        if "transfer" in low and "payee" in low and "different" in low and "customer" in low:
            return ("f.cp_senders_30m" if window==30 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "transfer" in low and "payee" in low and "different" in low and "account" in low:
            names={15:"f.senders_15m",30:"f.cp_senders_30m",60:("f.senders_to_cp_60m" if "current" in low or "including this transfer" in low else "f.payers_60m")}
            return (names.get(window) or f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "largest" in low and "transfer" in low:
            return ("f.tr_max_60m" if window==60 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "same device" in low and "failed login" in low:
            return ("f.dev_fail_30m" if window==30 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "device" in low and ("transfer" in low or "cash-out" in low or "cash out" in low) and ("10000" in low or "10,000" in low):
            return ("f.dev_big_60m" if window==60 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "different" in low and "device" in low and "login" in low:
            return ("f.devices_60m" if window==60 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "different" in low and "customer" in low and "same device" in low:
            return ("f.dev_people_60m" if window==60 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "sum" in low and ("transfer" in low or "login" in low):
            return ("f.cust_amt_60m" if window==60 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "first seen" in low and "missing" in low and "transfer" in low and "sum" in low:
            return ("f.out_new_sum_90m" if window==90 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "sum" in low and "outgoing" in low and ("current event" in low or "including this event" in low):
            return ("f.out_sum_30m_inc" if window==30 else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
        if "sum" in low and "outgoing" in low:
            return (f"f.out_sum_{window}m" if window in (15,30,60,90) else f"unknown.{hashlib.sha1(low.encode()).hexdigest()[:12]}"),None,"number"
    if "failed login" in low or "failed to log in" in low or "failed log-in" in low:
        if window is None:
            m2 = re.search(r"in the (\d+) minutes?", low); window = int(m2.group(1)) if m2 else 45
        if window==25:
            return "f.failed_25m",None,"number"
        return f"f.failed_logins_{window}m",None,"number"
    if "outgoing payment" in low or "outgoing transaction" in low or "outgoing debit" in low:
        window = window or 10
        if window==60:
            return "f.out_cnt_60m",None,"number"
        return f"f.out_count_{window}m",None,"number"
    if "sim swap" in low or "sim was swapped" in low:
        return "f.mins_since_sim_swap", None, "number"
    if "last successful login" in low or "last login that succeeded" in low:return "f.mins_since_login",None,"number"
    if "last failed login" in low or "latest failed login" in low:return "f.mins_since_fail",None,"number"
    if "password reset" in low and "minutes" in low:return "f.mins_since_reset",None,"number"
    if "latest password reset" in low or "most recent password reset" in low:return "f.last_reset_method",None,"string"
    if "minutes" in low and "device change" in low:return "f.mins_since_device_change",None,"number"
    if "latest device change" in low or "most recent device change" in low:return "f.new_device",None,"string"
    if "latest transfer" in low and "memo" in low:return "f.last_memo",None,"string"
    if "latest" in low and "memo" in low and ("cash-out" in low or "cash out" in low):return "f.last_out_memo",None,"string"
    if "last outgoing payment" in low or "latest outgoing payment" in low:return "f.mins_since_out",None,"number"
    if "last added this payee" in low or "beneficiary" in low and "minutes" in low:return "counterparty.mins_since_beneficiary_add",None,"number"
    if "could still spend" in low or "available balance" in low:return "account.balance",None,"number"
    if "event type" in low or "type of this event" in low:return "event.type",None,"string"
    if "customer identifier" in low or "customer id" in low:return "customer.id",None,"string"
    if "customer's account" in low or "source account" in low:return "event.account_id",None,"string"
    if "payee" in low and ("never paid" in low or "new" in low or "first time" in low):
        return "counterparty.is_new", None, "bool"
    if "payee" in low and ("paid before" in low or "paid this payee" in low):return "counterparty.is_new",None,"bool"
    if "days ago" in low and "first paid" in low and "payee" in low:return "counterparty.first_seen_days",None,"number"
    if "fraudster" in low and "confirmed" in low and ("payee" in low or "counterparty" in low):
        return "counterparty.confirmed_fraud", None, "bool"
    if "hour" in low and ("dhaka" in low or "clock" in low):return "txn.hour",None,"number"
    if "usual city" in low and any(w in low for w in ("same", "matches", "match", "equals")):return "txn.geo_is_home",None,"bool"
    if "amount as a percentage" in low or "amount times 100" in low or ("amount" in low and "monthly outgoing" in low):return "txn.amount_pct_of_monthly_avg",None,"number"
    pats = [
        ("average monthly outgoing", "customer.avg_monthly_out", "number"),
        ("customer's average monthly out", "customer.avg_monthly_out", "number"),
        ("account age", "customer.account_age_days", "number"),
        ("days since the account was opened", "customer.account_age_days", "number"),
        ("last active", "customer.last_active_days", "number"),
        ("last activity", "customer.last_active_days", "number"),
        ("customer's age band", "customer.age_band", "string"),
        ("age band", "customer.age_band", "string"),
        ("customer is", "customer.segment", "string"),
        ("customer's segment", "customer.segment", "string"),
        ("usual city", "customer.home_geo", "string"), ("usual district", "customer.home_geo", "string"),
        ("location", "event.geo", "string"), ("from the city", "event.geo", "string"),
        ("transfer rail", "event.rail", "string"),
        ("memo", "event.memo", "string"), ("amount", "event.amount", "number"),
        ("login succeeded", "event.success", "bool"), ("login worked", "event.success", "bool"),
        ("merchant category", "event.merchant.category", "string"),
        ("merchant sells", "event.merchant.category", "string"),
        ("merchant identifier", "event.merchant.id", "string"),
        ("merchant id", "event.merchant.id", "string"),
        ("merchant's country", "event.merchant.country", "string"),
        ("entry mode", "event.entry_mode", "string"), ("kind of bill", "event.biller_category", "string"),
        ("device used", "event.device_id", "string"),
        ("old device", "event.old_device_id", "string"),
        ("new device", "event.new_device_id", "string"),
        ("password reset method", "event.password_method", "string"),
        ("how the password was reset", "event.password_method", "string"),
        ("account saved as a beneficiary", "event.beneficiary.account_id", "string"),
        ("beneficiary account", "event.beneficiary.account_id", "string"),
        ("beneficiary bank", "event.beneficiary.bank", "string"),
        ("beneficiary name", "event.beneficiary.name", "string"),
        ("payee account", "counterparty.account_id", "string"),
        ("payee bank", "counterparty.bank", "string"),
        ("payee name", "counterparty.name", "string"),
        ("salary payer", "event.source", "string"),
        ("who paid the salary", "event.source", "string"),
        ("remittance origin", "event.source_country", "string"),
        ("where the remittance came from", "event.source_country", "string"),
        ("earlier event sequence", "event.ref_seq", "number"),
        ("event the verdict is about", "event.ref_seq", "number"),
        ("analyst verdict", "event.verdict", "string"),
    ]
    found = next(((p,k,t) for p,k,t in pats if p in low), None)
    if not found:
        return None
    _, path, typ = found
    v: Any = qv
    if v is None:
        if typ == "bool": v = _value(low, "bool")
        elif typ == "number":
            mm = re.search(r"-?\d+", low); v = int(mm.group()) if mm else None
        else:
            # Text-valued conditions use quoted values or an unambiguous enum.
            v = _value(low, typ)
    return path, v, typ


def _compare(fact: Any, op: str, value: Any) -> bool:
    if op == "missing": return fact is MISSING or fact is None
    if fact is MISSING or fact is None or value is MISSING: return False
    if op in ("eq", "ne"):
        if type(fact) is not type(value): return False
        result = fact == value
        return result if op == "eq" else not result
    if op in ("in", "notin"):
        result = any(type(fact) is type(v) and fact == v for v in value)
        return result if op == "in" else not result
    if op == "contains":
        return isinstance(fact, str) and any(keytext(v) in keytext(fact) for v in value)
    if type(fact) not in (int, float) or isinstance(fact, bool) or not isinstance(value, (int,float)) or isinstance(value,bool): return False
    return {"gt": fact > value, "gte": fact >= value, "lt": fact < value, "lte": fact <= value}.get(op, False)


def _atomic(clause: str) -> dict | None:
    c = clause.strip(" ,.;:")
    low = c.casefold()
    quoted = re.search(r'"([^"]*)"',c)
    qv = quoted.group(1) if quoted else None
    # Elapsed-event predicates express a numeric comparison with the age fact.
    mm = re.search(r"(?:latest )?(?:sim was swapped|sim swap was|sim was swapped)\s+(\d+)\s+minutes? ago or less", low)
    if mm: return {"path":"f.mins_since_sim_swap", "op":"lte", "value":int(mm.group(1))}
    mm = re.search(r"(?:latest )?(?:sim swap|sim) (?:happened |occurred )?within\s+(\d+)\s+minutes?", low)
    if mm: return {"path":"f.mins_since_sim_swap", "op":"lte", "value":int(mm.group(1))}
    if re.search(r"^(?:it'?s|this is|the event is) (?:a )?transfer\b", low):
        if "payee" in low and ("never paid" in low or "new" in low):
            return {"all":[{"event_type":"TRANSFER"},{"path":"counterparty.is_new","op":"eq","value":True}]}
        return {"event_type":"TRANSFER"}
    if "counterparty.is_new" in (p[0] for p in [_fact_path(c)] if p) and re.search(r"\b(?:is|was) new\b|never paid",low):
        return {"path":"counterparty.is_new","op":"eq","value":True}
    if "counterparty.is_new" in (p[0] for p in [_fact_path(c)] if p) and ("not new" in low or "paid this payee before" in low or "paid before" in low):
        return {"path":"counterparty.is_new","op":"eq","value":False}
    if "fraudster" in low and "confirmed" in low and ("payee" in low or "counterparty" in low):
        return {"path":"counterparty.confirmed_fraud","op":"eq","value":True}
    # A phrase can be a known feature or a direct event-type predicate.
    for typ, aliases in {
        "LOGIN": ("login",), "TRANSFER": ("transfer",), "MFS_CASHOUT": ("mfs cash-out", "cash out"),
        "CARD_TXN": ("card payment",), "BILL_PAY": ("bill payment",),
        "SIM_SWAP": ("sim swap",), "DEVICE_CHANGE": ("device change",),
        "PASSWORD_RESET": ("password reset",), "BENEFICIARY_ADD": ("beneficiary", "payee was added"),
    }.items():
        if any(a in low for a in aliases) and re.search(r"\b(if|is|was|event|happened|made|a|an)\b", low):
            if low.startswith(("the event", "this event", "it is", "it was", "the customer made", "there was")) or "event type" in low:
                return {"event_type": typ}
    # Comparators, with boundary phrases first.
    ops = [(r"is missing or null|is missing", "missing", None),
           (r"is not equal to|is something other than|is not", "ne", "string"),
           (r"is one of", "in", "string"), (r"is none of", "notin", "string"),
           (r"contains any of these, ignoring case", "contains", "string"),
           (r"at least|at most|or more|or less|no more than", "boundary", None),
           (r"more than|greater than", "gt", None), (r"less than|fewer than", "lt", None),
           (r"equals|is exactly|is equal to", "eq", None),
           (r"\bis\b", "eq", None)]
    parsed = _fact_path(c)
    if not parsed:
        # The published language explicitly permits a well-formed rule to
        # reference a fact outside the keyword table. Such a fact is missing,
        # so comparisons are false and an is-missing condition is true.
        op_present=any(re.search(p,low) for p,_,_ in ops)
        if not op_present:return None
        path="unknown."+hashlib.sha1(low.encode("utf-8")).hexdigest()[:12]
        inferred=None;typ="number" if re.search(r"\bnumber\b",low) or re.search(r"\d",low) else "string"
    else:
        path,inferred,typ=parsed
    for pat, op, _ in ops:
        hit = re.search(pat, low)
        if not hit: continue
        if op == "missing": return {"path": path, "op": "missing", "value": None}
        tail = c[hit.end():].strip(" :")
        if op == "boundary":
            actual = "gte" if re.search(r"at least|or more", hit.group(), re.I) else "lte"
        else: actual = op
        if actual in ("in", "notin", "contains"):
            vals = re.findall(r'"([^"]*)"', tail)
            if not vals:
                vals = [x.strip() for x in re.split(r",|\bor\b", tail) if x.strip()]
            value = vals
        elif re.search(r"\bthe string\b",tail,re.I):
            string_literal=re.search(r'"([^"]*)"',tail)
            value=string_literal.group(1) if string_literal else tail.split("the string",1)[-1].strip()
        elif re.search(r"\bthe number\b",tail,re.I):
            number_literal=re.search(r"-?\d+",tail)
            value=int(number_literal.group()) if number_literal else MISSING
        elif typ == "string":
            value = qv if qv is not None else _value(tail,typ)
        elif inferred is None:
            # A count condition contains both its count threshold and its
            # independent time-window length. Use the threshold before the
            # boundary phrase, never the window size after it.
            if path.startswith("f.") and ("count" in path or "logins_" in path):
                prior = re.search(r"(-?\d+)\s+(?:or more|or less|at least|at most|or fewer|or greater)", low)
                value = int(prior.group(1)) if prior else _value(tail, typ)
            else:value = _value(tail, typ)
        else:
            # Use threshold after the operator, not a window in the clause.
            nums = re.findall(r"-?\d+", tail)
            value = int(nums[0]) if nums else inferred
        if value is MISSING or value is None: return None
        return {"path": path, "op": actual, "value": value}
    # Recognized facts sometimes have the comparison in a short form.
    if path == "counterparty.is_new" and re.search(r"\b(is|was) new\b", low):
        return {"path": path, "op": "eq", "value": True}
    # SIM-swap duration: “was swapped X minutes ago or less” is minutes <= X.
    mm = re.search(r"(?:sim (?:was )?swapped|swap was)\s+(\d+)\s+minutes? ago or less", low)
    if mm: return {"path":"f.mins_since_sim_swap", "op":"lte", "value":int(mm.group(1))}
    # “within N minutes” describes elapsed minutes since an event.
    mm = re.search(r"(?:within|in the last|during the last)\s+(\d+)\s+minutes?", low)
    if mm and path == "f.mins_since_sim_swap": return {"path":path,"op":"lte","value":int(mm.group(1))}
    return None


def _split_bool(s: str, word: str) -> list[str]:
    # Split only outside quotes and parentheses.
    out=[]; start=0; quote=False; depth=0; i=0
    while i < len(s):
        if s[i] == '"': quote=not quote
        elif not quote:
            if s[i] == "(": depth += 1
            elif s[i] == ")": depth -= 1
            elif depth == 0:
                m=re.match(r"\s+"+word+r"\s+", s[i:], re.I)
                if m:
                    # “two or more” and “five or less” are numeric bounds,
                    # not Boolean separators between condition clauses.
                    tail=s[i+m.end():]
                    before=s[start:i].rstrip()
                    if word.casefold()=="or" and (re.match(r"(?:more|less|fewer)\b",tail,re.I) or (re.match(r"null\b",tail,re.I) and re.search(r"\bmissing\s*$",before,re.I))):
                        i += m.end(); continue
                    out.append(s[start:i].strip()); i += m.end(); start=i; continue
        i+=1
    if out: out.append(s[start:].strip())
    return out or [s.strip()]


def _split_commas(s: str) -> list[str]:
    out=[];start=0;quote=False;i=0
    while i<len(s):
        if s[i]=='"':quote=not quote
        elif s[i]=="," and not quote:out.append(s[start:i].strip());start=i+1
        i+=1
    if out:out.append(s[start:].strip())
    return [x for x in out if x]


def _mask_quoted(text: str) -> tuple[str, list[str]]:
    """Hide text literals while parsing rule control words."""
    literals=[]
    def replace(match):
        literals.append(match.group(0))
        return f"__quoted_literal_{len(literals)-1}__"
    masked=re.sub(r'"[^"\\]*(?:\\.[^"\\]*)*"',replace,text)
    return masked,literals


def _restore_quoted(text: str, literals: list[str]) -> str:
    for i,value in enumerate(literals):
        text=text.replace(f"__quoted_literal_{i}__",value)
    return text


def parse_condition(text: str) -> dict:
    s=text.strip().rstrip(".").strip(" ,;:")
    # Strip common narrative introductions, retain every factual clause.
    s=re.sub(r"^(?:if\s+|when\s+|provided that\s+)","",s,flags=re.I)
    group_kind=("any" if re.match(r"^any one of these\s*:",s,re.I) else
                "all" if re.match(r"^(?:all of these|three things come together|two things come together)\s*:",s,re.I) else None)
    if re.match(r"^(?:all of an empty list of conditions are met, which is always true|all conditions in an empty group are met)\.?$",s,re.I):return {"const":True}
    if re.match(r"^(?:one of an empty list of values, which is never true|any condition in an empty group is met)\.?$",s,re.I):return {"const":False}
    if "empty list" in s.casefold():
        if re.search(r"(?:one of|contains any of).*empty list.*never true",s,re.I):return {"const":False}
        if re.search(r"(?:none of|is none of).*empty list",s,re.I):return {"const":True}
    s=re.sub(r"\bthen\b", " ", s, flags=re.I)
    s=re.sub(r"\b(?:decline|hold|approve) it\b.*$", "", s, flags=re.I)
    s=re.sub(r"\b(?:and )?(?:don.t check any further rules|keep checking the rest)\b.*$", "", s, flags=re.I)
    s=re.sub(r"\b(?:as an account takeover|as mule activity|as a social engineering scam|as card testing|as dormant reactivation|with no fraud reason)\b.*$", "", s, flags=re.I)
    s=re.sub(r"\b(?:and )?freeze the account\b", "", s, flags=re.I)
    s=re.sub(r"\bon top of both of those\b", "", s, flags=re.I)
    s=re.sub(r"\b(?:all of these|any one of these|both of the following|three things come together|two things come together)\s*:\s*", "", s, flags=re.I)
    s=re.sub(r"\bboth\s+", "", s, flags=re.I)
    s=s.replace("either ", "").replace("any one of these: ", "")
    if re.match(r"^(?:it is not the case that|not the case that)\s+",s,re.I):
        return {"not":parse_condition(re.sub(r"^(?:it is not the case that|not the case that)\s+","",s,flags=re.I))}
    # Parenthetical examples in the desk's wording explain the four outgoing
    # payment kinds; they are not separate conditions.
    s=re.sub(r"\([^()]*\)"," ",s)
    if group_kind:
        s=re.sub(r"\s+and\s*$", "", s, flags=re.I)
        parts=_split_commas(s)
        if len(parts)>1:return {group_kind:[parse_condition(p) for p in parts]}
    # Explicit “A and on top ... either B or C” has normal precedence here.
    ands=_split_bool(s,"and")
    if len(ands)>1:
        return {"all":[parse_condition(x) for x in ands]}
    ors=_split_bool(s,"or")
    if len(ors)>1:
        return {"any":[parse_condition(x) for x in ors]}
    # “unless” is not part of the published language.
    atom=_atomic(s)
    if atom is None: raise ValueError("unrecognized condition: "+s)
    return atom


def parse_outcome(text: str, default: dict) -> tuple[dict,bool,bool]:
    low=text.casefold()
    d=copy.deepcopy(default)
    # Match complete outcome wording; reasons are interpreted independently.
    if re.search(r"\bhold it\b|\bhold (?:the event|this|it)\b",low): d["decision"]="HOLD"
    elif re.search(r"\bdecline it\b|\bdecline (?:the event|this|it)\b",low): d["decision"]="DECLINE"
    elif re.search(r"\bapprove it\b|\bapprove (?:the event|this|it)\b",low): d["decision"]="APPROVE"
    # Most texts phrase outcomes as “hold it ... as ...”. Accept more flexible grammar.
    elif re.search(r"\bhold\b",low): d["decision"]="HOLD"
    elif re.search(r"\bdecline\b",low): d["decision"]="DECLINE"
    elif re.search(r"\bapprove\b",low): d["decision"]="APPROVE"
    reason=("ACCOUNT_TAKEOVER" if "account takeover" in low else
            "MULE_ACTIVITY" if "mule activity" in low else
            "SOCIAL_ENGINEERING_SCAM" if "social engineering scam" in low else
            "CARD_TESTING" if "card testing" in low else
            "DORMANT_REACTIVATION" if "dormant reactivation" in low else
            "NONE" if "no fraud reason" in low else d.get("reason","NONE"))
    d["reason"]=reason
    freeze="freeze the account" in low
    stop="don't check any further rules" in low or "do not check any further rules" in low
    return d,freeze,stop


def compile_ruleset(ruleset: dict) -> dict:
    if not isinstance(ruleset,dict): raise ValueError("ruleset")
    default=ruleset.get("default",{"decision":"APPROVE","reason":"NONE"})
    if not isinstance(default,dict) or default.get("decision") not in {"APPROVE","HOLD","DECLINE"} or not isinstance(default.get("reason","NONE"),str):
        raise ValueError("default")
    rule_list=ruleset.get("rules",[])
    if not isinstance(rule_list,list):raise ValueError("rules")
    compiled=[]
    seen_ids=set()
    for r in rule_list:
        if not isinstance(r,dict) or not isinstance(r.get("id"),str) or not r["id"] or not isinstance(r.get("text"),str):
            raise ValueError("rule")
        if r["id"] in seen_ids:raise ValueError("duplicate rule id")
        seen_ids.add(r["id"])
        if not isinstance(r.get("priority",0),int) or isinstance(r.get("priority",0),bool):raise ValueError("priority")
        if not isinstance(r.get("enabled",True),bool):raise ValueError("enabled")
        if not r.get("enabled",True): continue
        text=r.get("text","")
        control_text,literals=_mask_quoted(text)
        # Desk wording allows the outcome to appear before or after the
        # condition. Remove only the mandated outcome tail phrases, leaving
        # all factual condition language for the compiler.
        if not re.search(r"\b(?:decline|hold|approve)(?: it| this| the event)?\b",control_text,re.I): raise ValueError("outcome")
        cond_text=control_text
        cond_text=re.sub(r"\b(?:decline|hold|approve)(?: it| this| the event)?\b", " ",cond_text,flags=re.I)
        cond_text=re.sub(r"\bfor the analysts\b", " ",cond_text,flags=re.I)
        cond_text=re.sub(r"\b(?:as an account takeover|as mule activity|as a social engineering scam|as card testing|as dormant reactivation|with no fraud reason)\b", " ",cond_text,flags=re.I)
        cond_text=re.sub(r"\band freez(?:e|ing) the account\b", " ",cond_text,flags=re.I)
        cond_text=re.sub(r"\band don.t check any further rules\b|\band do not check any further rules\b|\band keep checking the rest\b", " ",cond_text,flags=re.I)
        cond_text=re.sub(r"\bonce that matches\b.*$", " ",cond_text,flags=re.I)
        cond_text=_restore_quoted(cond_text,literals)
        cond=parse_condition(cond_text)
        out,freeze,stop=parse_outcome(control_text,default)
        compiled.append({"id":r["id"],"priority":r.get("priority",0),"condition":cond,"outcome":out,"freeze":freeze,"stop":stop,"text":text})
    return {"default":default,"rules":sorted(compiled,key=lambda x:(x["priority"],x["id"]))}


def eval_cond(node: dict, facts: dict) -> bool:
    if "const" in node:return bool(node["const"])
    if "all" in node:return all(eval_cond(x,facts) for x in node["all"])
    if "any" in node:return any(eval_cond(x,facts) for x in node["any"])
    if "not" in node:return not eval_cond(node["not"],facts)
    if "event_type" in node:return facts.get("event.type",MISSING)==node["event_type"]
    return _compare(facts.get(node["path"],MISSING),node["op"],node.get("value"))


def infer_fact_refs(node: dict, out: set[str] | list[str]) -> None:
    if "all" in node or "any" in node:
        for x in node.get("all",node.get("any",[])):infer_fact_refs(x,out)
    elif "not" in node:infer_fact_refs(node["not"],out)
    elif "path" in node:
        ref=node["path"]
        if isinstance(out,set):out.add(ref)
        elif ref not in out:out.append(ref)
    elif "event_type" in node:
        ref="event.type"
        if isinstance(out,set):out.add(ref)
        elif ref not in out:out.append(ref)

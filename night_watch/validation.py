"""Request-envelope and event schema validation."""
from __future__ import annotations

import re
from datetime import date

from .common import MISSING, MONEY_TYPES, getpath, ts

def validate_event(e: dict) -> str | None:
    """Return the contract error code for an invalid, single-problem event."""
    typ=e.get("type")
    def has(path):return getpath(e,path) is not MISSING
    def integer(v,minimum=None):return isinstance(v,int) and not isinstance(v,bool) and (minimum is None or v>=minimum)
    req={
      "SESSION_START":["config"],"SESSION_END":[],"RULES_UPDATE":["rules"],
      "LOGIN":["customer","device_id","geo","success"],"SIM_SWAP":["customer"],
      "DEVICE_CHANGE":["customer","old_device_id","new_device_id"],
      "PASSWORD_RESET":["customer","device_id","method"],
      "BENEFICIARY_ADD":["customer","beneficiary"],"ANALYST_VERDICT":["ref_seq","verdict"],
      "TRANSFER":["customer","account_id","amount","rail","device_id","geo","counterparty"],
      "MFS_CASHOUT":["customer","account_id","amount","geo","agent_id"],
      "CARD_TXN":["customer","account_id","amount","card_id","merchant","entry_mode"],
      "BILL_PAY":["customer","account_id","amount","biller_category"],
      "SALARY_CREDIT":["customer","account_id","amount","source"],
      "REMITTANCE_IN":["customer","account_id","amount","source_country"],
    }
    if typ not in req:return None  # the caller returns UNKNOWN_TYPE
    for k in req[typ]:
        if not has(k):return "MISSING_FIELD"
    if "customer" in req[typ]:
        c=e.get("customer")
        if not isinstance(c,dict):return "INVALID_FIELD"
        if any(k not in c for k in ("id","segment","age_band","account_age_days","last_active_days","avg_monthly_out","home_geo")):return "MISSING_FIELD"
        if any(not isinstance(c[k],str) for k in ("id","segment","age_band","home_geo")):return "INVALID_FIELD"
        if c["segment"] not in {"STUDENT","SALARIED","BUSINESS","ELDERLY","EXPAT_FAMILY","GENERAL"}:return "INVALID_FIELD"
        if c["age_band"] not in {"18-25","26-35","36-45","46-59","60+"}:return "INVALID_FIELD"
        if any(not integer(c[k],0) for k in ("account_age_days","last_active_days","avg_monthly_out")):return "INVALID_FIELD"
    if typ=="SESSION_START":
        c=e["config"]
        if not isinstance(c,dict):return "INVALID_FIELD"
        for k in ("night_start","night_end","hold_capacity_per_hour","gap_timeout_ms","accounts","rules"):
            if k not in c:return "MISSING_FIELD"
        if not integer(c["hold_capacity_per_hour"],0) or not integer(c["gap_timeout_ms"],0) or not isinstance(c["accounts"],list):return "INVALID_FIELD"
        try:
            night_start=ts(c["night_start"]);night_end=ts(c["night_end"])
            if night_end<=night_start:return "INVALID_FIELD"
        except Exception:return "INVALID_FIELD"
        if not isinstance(c["rules"],dict):return "INVALID_FIELD"
        account_ids=set();customer_ids=set()
        for a in c["accounts"]:
            if not isinstance(a,dict) or not all(k in a for k in ("account_id","customer_id","balance")):return "MISSING_FIELD"
            if not isinstance(a["account_id"],str) or not isinstance(a["customer_id"],str) or not integer(a["balance"],0):return "INVALID_FIELD"
            if a["account_id"] in account_ids or a["customer_id"] in customer_ids:return "INVALID_FIELD"
            account_ids.add(a["account_id"]);customer_ids.add(a["customer_id"])
    if typ in MONEY_TYPES and (not integer(e.get("amount"),1) or not isinstance(e.get("account_id"),str)):return "INVALID_FIELD"
    if typ=="LOGIN" and not isinstance(e.get("success"),bool):return "INVALID_FIELD"
    str_fields={
      "LOGIN":("device_id","geo"),"DEVICE_CHANGE":("old_device_id","new_device_id"),
      "PASSWORD_RESET":("device_id","method",),"MFS_CASHOUT":("geo","agent_id"),
      "CARD_TXN":("card_id",),"BILL_PAY":("biller_category",),
      "SALARY_CREDIT":("source",),"REMITTANCE_IN":("source_country",),
    }
    if any(not isinstance(e.get(k),str) for k in str_fields.get(typ,())):return "INVALID_FIELD"
    if typ=="REMITTANCE_IN" and not isinstance(e.get("source_country"),str):return "INVALID_FIELD"
    if typ=="TRANSFER":
        if e.get("rail") not in ("NPSB","BEFTN","RTGS","INTERNAL"):return "INVALID_FIELD"
        cp=e.get("counterparty")
        if not isinstance(cp,dict):return "INVALID_FIELD"
        if not all(k in cp for k in ("account_id","bank","name","first_seen")):return "MISSING_FIELD"
        if not all(isinstance(cp[k],str) for k in ("account_id","bank","name")):return "INVALID_FIELD"
        if cp["first_seen"] is not None:
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}",cp["first_seen"]):return "INVALID_FIELD"
                date.fromisoformat(cp["first_seen"])
            except Exception:return "INVALID_FIELD"
    if typ in ("TRANSFER","MFS_CASHOUT") and "memo" in e and e["memo"] is not None and not isinstance(e["memo"],str):return "INVALID_FIELD"
    if typ=="CARD_TXN":
        if not isinstance(e.get("merchant"),dict) or e.get("entry_mode") not in ("ONLINE","POS"):return "INVALID_FIELD"
        if not all(k in e["merchant"] for k in ("id","category","country")):return "MISSING_FIELD"
        if not all(isinstance(e["merchant"][k],str) for k in ("id","category","country")):return "INVALID_FIELD"
    if typ=="BENEFICIARY_ADD":
        b=e.get("beneficiary")
        if not isinstance(b,dict):return "INVALID_FIELD"
        if not all(k in b for k in ("account_id","bank","name")):return "MISSING_FIELD"
        if not all(isinstance(b[k],str) for k in ("account_id","bank","name")):return "INVALID_FIELD"
    if typ=="ANALYST_VERDICT" and (not integer(e["ref_seq"],1) or e["verdict"] not in ("FRAUD","LEGIT")):return "INVALID_FIELD"
    return None

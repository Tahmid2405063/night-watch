"""Per-night state, event ordering, ledger, and historical feature computation."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import time
from collections import Counter
from datetime import date, timedelta

from .common import IN_TYPES, MISSING, MONEY_TYPES, OUT_TYPES, event_account, event_customer, event_customer_id, ts
from .rules import compile_ruleset, eval_cond, infer_fact_refs

class Night:
    def __init__(self, start: dict):
        self.lock=threading.RLock(); self.cv=threading.Condition(self.lock)
        self.id=start["session_id"]; self.config=start.get("config",{})
        self.next_seq=1; self.pending={}; self.responses={}; self.payloads={}; self.history=[]
        self.rejected={}; self.last_event_ts=None
        self.accounts={a["account_id"]:{"owner":a.get("customer_id"),"balance":a.get("balance",0),"frozen":False} for a in self.config.get("accounts",[])}
        self.ruleset=None; self.compile_failed=False; self.start_compile_failed=False; self.closed=False
        self.gap_ms=int(self.config.get("gap_timeout_ms",1500)); self.hold_cap=int(self.config.get("hold_capacity_per_hour",0))
        self.holds={}; self.hold_used=Counter(); self.fraud_payees=set(); self.last_beneficiary={}; self.seq_given_up=set()
        try:self.ruleset=compile_ruleset(self.config.get("rules",{}))
        except Exception:
            self.start_compile_failed=True
            self.compile_failed=True
            self.ruleset={"default":copy.deepcopy(self.config.get("rules",{}).get("default",{"decision":"APPROVE","reason":"NONE"})),"rules":[]}

    def body_error(self,code):return {"error":code}

    def submit(self,e:dict)->tuple[int,dict]:
        seq=e.get("seq")
        if not isinstance(seq,int) or isinstance(seq,bool) or seq<1:return 400,self.body_error("INVALID_FIELD")
        payload=json.dumps(e,sort_keys=True,separators=(",",":"),ensure_ascii=False)
        digest=hashlib.sha256(payload.encode()).hexdigest()
        with self.cv:
            rejected=self.rejected.get((seq,digest))
            if rejected is not None:return rejected
            if seq in self.responses:
                if self.payloads[seq]!=digest:return 409,self.body_error("PAYLOAD_MISMATCH")
                return self.responses[seq]
            if seq in self.pending:
                if self.pending[seq][1]!=digest:return 409,self.body_error("PAYLOAD_MISMATCH")
                deadline=self.pending[seq][0]+max(.02,self.gap_ms/1000)+.25
            else:
                if seq<self.next_seq:return 409,self.body_error("STALE_SEQ")
                self.pending[seq]=(time.monotonic(),digest,e)
                deadline=time.monotonic()+max(.02,self.gap_ms/1000)+.25
            while seq not in self.responses:
                rejected=self.rejected.get((seq,digest))
                if rejected is not None:return rejected
                self._pump()
                rejected=self.rejected.get((seq,digest))
                if rejected is not None:return rejected
                if seq in self.responses:break
                now=time.monotonic()
                # If a higher sequence is waiting, release the gap after its configured timeout.
                higher=[n for n in self.pending if n>self.next_seq]
                if higher:
                    first=min(higher); arrived=self.pending[first][0]
                    remaining=arrived+self.gap_ms/1000-now
                    if remaining<=0:
                        self.seq_given_up.add(self.next_seq); self.next_seq+=1; self._pump(); continue
                else: remaining=deadline-now
                if remaining<=0:
                    self.seq_given_up.add(self.next_seq); self.next_seq+=1; self._pump(); continue
                self.cv.wait(min(remaining,.1))
            return self.responses[seq]

    def _pump(self):
        while self.next_seq in self.pending:
            arrived,digest,e=self.pending.pop(self.next_seq)
            event_ts=ts(e["ts"])
            if self.last_event_ts is not None and event_ts<=self.last_event_ts:
                self.rejected[(self.next_seq,digest)]=(400,self.body_error("INVALID_FIELD"))
                self.cv.notify_all()
                # An invalid event does not consume its sequence. The caller
                # may retry that seq with a corrected, strictly later ts.
                break
            status,body=self.process(e)
            self.responses[self.next_seq]=(status,body);self.payloads[self.next_seq]=digest
            self.last_event_ts=event_ts
            if status == 200:self.history.append(copy.deepcopy(e))
            self.next_seq+=1
            self.cv.notify_all()

    def _event_facts(self,e,account,bal_before):
        typ=e.get("type"); c=event_customer(e); cp=e.get("counterparty",{}) or {}; ts0=ts(e["ts"])
        facts={"event.type":typ,"event.amount":e.get("amount",MISSING),"event.account_id":event_account(e),"event.customer":c,
          "event.geo":e.get("geo",MISSING),"event.device_id":e.get("device_id",MISSING),"event.rail":e.get("rail",MISSING),"event.memo":e.get("memo",MISSING),
          "event.success":e.get("success",MISSING),"event.merchant.name":(e.get("merchant") or {}).get("name",MISSING),
          "event.merchant.id":(e.get("merchant") or {}).get("id",MISSING),
          "event.merchant.category":(e.get("merchant") or {}).get("category",MISSING),"event.merchant.country":(e.get("merchant") or {}).get("country",MISSING),
          "event.entry_mode":e.get("entry_mode",MISSING),"event.biller_category":e.get("biller_category",MISSING),"event.agent_id":e.get("agent_id",MISSING),
          "event.card_id":e.get("card_id",MISSING),"event.password_method":e.get("method",MISSING),
          "event.old_device_id":e.get("old_device_id",MISSING),"event.new_device_id":e.get("new_device_id",MISSING),
          "event.source":e.get("source",MISSING),"event.source_country":e.get("source_country",MISSING),
          "event.verdict":e.get("verdict",MISSING),"event.ref_seq":e.get("ref_seq",MISSING),
          "event.beneficiary.account_id":(e.get("beneficiary") or {}).get("account_id",MISSING),
          "event.beneficiary.bank":(e.get("beneficiary") or {}).get("bank",MISSING),
          "event.beneficiary.name":(e.get("beneficiary") or {}).get("name",MISSING),
          "event.source":e.get("source",MISSING),"event.source_country":e.get("source_country",MISSING),
          "event.customer.id":c.get("id",MISSING),"event.customer.segment":c.get("segment",MISSING),
          "event.customer.age_band":c.get("age_band",MISSING),"event.customer.account_age_days":c.get("account_age_days",MISSING),
          "event.customer.last_active_days":c.get("last_active_days",MISSING),"event.customer.avg_monthly_out":c.get("avg_monthly_out",MISSING),
          "event.customer.home_geo":c.get("home_geo",MISSING),
          "event.counterparty.account_id":cp.get("account_id",MISSING),"event.counterparty.bank":cp.get("bank",MISSING),
          "event.counterparty.name":cp.get("name",MISSING),"event.counterparty.first_seen":cp.get("first_seen",MISSING),
          "customer.id":c.get("id",MISSING),"customer.segment":c.get("segment",MISSING),"customer.age_band":c.get("age_band",MISSING),
          "customer.account_age_days":c.get("account_age_days",MISSING),"customer.last_active_days":c.get("last_active_days",MISSING),
          "customer.avg_monthly_out":c.get("avg_monthly_out",MISSING),"customer.home_geo":c.get("home_geo",MISSING),
          "counterparty.account_id":cp.get("account_id",MISSING),"counterparty.bank":cp.get("bank",MISSING),"counterparty.name":cp.get("name",MISSING),
          "counterparty.is_new":cp.get("first_seen") is None if typ=="TRANSFER" else MISSING,
          "counterparty.is_fraudster":(cp.get("account_id") in self.fraud_payees) if typ=="TRANSFER" else MISSING,
          "counterparty.first_seen_days":MISSING,"account.balance":bal_before if typ in OUT_TYPES else MISSING}
        if typ=="TRANSFER" and cp.get("first_seen"):
            try:facts["counterparty.first_seen_days"]=(ts0.date()-date.fromisoformat(cp["first_seen"])).days
            except Exception:pass
        swap=self._latest_before(e,"SIM_SWAP",customer=event_customer_id(e))
        facts["f.mins_since_sim_swap"]=MISSING if not swap else int((ts0-ts(swap["ts"])).total_seconds()//60)
        failures=[x for x in self.history if x.get("type")=="LOGIN" and event_customer_id(x)==event_customer_id(e) and x.get("success") is False and ts0-timedelta(minutes=45)<=ts(x["ts"])<=ts0]
        facts["f.failed_logins_45m"]=len(failures)
        outs=[x for x in self.history if x.get("type") in OUT_TYPES and event_account(x)==event_account(e) and ts0-timedelta(minutes=10)<=ts(x["ts"])<=ts0]
        facts["f.out_count_10m"]=len(outs)
        facts["f.out_count_15m"]=self._count_out(e,15);facts["f.out_count_20m"]=self._count_out(e,20);facts["f.out_count_25m"]=self._count_out(e,25);facts["f.out_count_30m"]=self._count_out(e,30);facts["f.out_count_60m"]=self._count_out(e,60)
        facts["f.out_sum_15m"]=self._sum_out(e,15);facts["f.out_sum_30m"]=self._sum_out(e,30);facts["f.out_sum_60m"]=self._sum_out(e,60);facts["f.out_sum_90m"]=self._sum_out(e,90)
        facts["f.failed_logins_20m"]=self._failed_count(e,20);facts["f.failed_logins_30m"]=self._failed_count(e,30);facts["f.failed_logins_60m"]=self._failed_count(e,60)
        facts["f.last_transfer_memo"]=self._latest_memo(e,{"TRANSFER"});facts["f.last_out_memo"]=self._latest_memo(e,{"TRANSFER","MFS_CASHOUT"})
        facts["f.mins_since_last_out"]=self._minutes_since(e,OUT_TYPES)
        facts["f.mins_since_failed_login"]=self._minutes_since_login(e,False)
        facts["f.mins_since_successful_login"]=self._minutes_since_login(e,True)
        facts["f.mins_since_device_change"]=self._minutes_since_type(e,"DEVICE_CHANGE")
        facts["f.mins_since_password_reset"]=self._minutes_since_type(e,"PASSWORD_RESET")
        facts["f.last_password_reset_method"]=self._latest_field(e,"PASSWORD_RESET","method")
        facts["f.last_new_device_id"]=self._latest_field(e,"DEVICE_CHANGE","new_device_id")
        facts["counterparty.mins_since_beneficiary_add"]=self._beneficiary_age(e)
        facts["account.balance"]=bal_before if typ in OUT_TYPES else MISSING
        facts["txn.hour"]=ts0.hour if typ in OUT_TYPES else MISSING
        facts["txn.geo_is_home"]=(e.get("geo")==c.get("home_geo")) if typ in OUT_TYPES and e.get("geo") is not None else MISSING
        facts["txn.amount_pct_of_monthly_avg"]=(e.get("amount",0)*100)//max(1,c.get("avg_monthly_out",0)) if typ in OUT_TYPES else MISSING
        facts["counterparty.confirmed_fraud"]=(cp.get("account_id") in self.fraud_payees) if typ=="TRANSFER" else MISSING
        facts["counterparty.first_seen_days"]=MISSING
        if typ=="TRANSFER" and cp.get("first_seen"):
            try:
                facts["counterparty.first_seen_days"]=(ts0.date()-date.fromisoformat(cp["first_seen"])).days
            except Exception:
                pass
        # Selected keyword-table history windows, dynamically computed by type/key.
        t=ts0
        aid=event_account(e)
        cid=event_customer_id(e)
        card=e.get("card_id")
        facts["f.bills_20m"]=0 if aid is not None else MISSING
        if aid is not None:
            facts["f.bills_20m"]=sum(x.get("type")== "BILL_PAY" and event_account(x)==aid and t-timedelta(minutes=20)<=ts(x["ts"])<=t for x in self.history)
        facts["f.card_30m"]=MISSING if card is None else sum(x.get("type")== "CARD_TXN" and x.get("card_id")==card and t-timedelta(minutes=30)<=ts(x["ts"])<=t for x in self.history)
        facts["f.card_cnt_5m"]=MISSING if card is None else sum(x.get("type")== "CARD_TXN" and x.get("card_id")==card and t-timedelta(minutes=5)<=ts(x["ts"])<=t for x in self.history)
        facts["f.card_txn_15m"]=MISSING if card is None else sum(x.get("type")== "CARD_TXN" and x.get("card_id")==card and t-timedelta(minutes=15)<=ts(x["ts"])<=t for x in self.history)
        facts["f.card_count_10m"]=MISSING if card is None else sum(x.get("type")== "CARD_TXN" and x.get("card_id")==card and t-timedelta(minutes=10)<=ts(x["ts"])<=t for x in self.history)
        facts["f.cash_count_60m"]=MISSING if cid is None else sum(x.get("type")== "MFS_CASHOUT" and event_customer_id(x)==cid and t-timedelta(minutes=60)<=ts(x["ts"])<=t for x in self.history)
        refs=set()
        for rule in self.ruleset["rules"]:infer_fact_refs(rule["condition"],refs)
        for ref in refs:
            if ref.startswith("f."):
                facts[ref]=self._compute_feature(ref,e,facts)
        return facts

    def _compute_feature(self,name,e,facts):
        t=ts(e["ts"])
        aid=event_account(e)
        cid=event_customer_id(e)
        card=e.get("card_id")
        device=e.get("device_id")
        cp=(e.get("counterparty") or {}).get("account_id")

        def in_window(x, minutes):
            return ts(x["ts"]) >= t-timedelta(minutes=minutes) and ts(x["ts"]) <= t

        if name=="f.agents_90m":
            if aid is None:return MISSING
            values={x.get("agent_id") for x in self.history if x.get("type")=="MFS_CASHOUT" and event_account(x)==aid and in_window(x,90) and x.get("agent_id") is not None}
            if e.get("type")=="MFS_CASHOUT" and e.get("agent_id") is not None:values.add(e["agent_id"])
            return len(values)
        if name=="f.bills_20m":
            return MISSING if aid is None else sum(x.get("type")== "BILL_PAY" and event_account(x)==aid and in_window(x,20) for x in self.history)
        if name=="f.card_30m" or name=="f.card_cnt_5m" or name=="f.card_count_10m" or name=="f.card_txn_15m":
            if card is None:return MISSING
            mins={"f.card_30m":30,"f.card_cnt_5m":5,"f.card_count_10m":10,"f.card_txn_15m":15}[name]
            return sum(x.get("type")== "CARD_TXN" and x.get("card_id")==card and in_window(x,mins) for x in self.history)
        if name=="f.card_max_120m" or name=="f.card_max_30m":
            if card is None:return MISSING
            mins=120 if name=="f.card_max_120m" else 30
            values=[x.get("amount",0) for x in self.history if x.get("type")== "CARD_TXN" and x.get("card_id")==card and in_window(x,mins)]
            if name=="f.card_max_120m" and e.get("type")== "CARD_TXN":values.append(e.get("amount",0))
            return max(values,default=MISSING)
        if name=="f.cash_count_60m":
            return MISSING if cid is None else sum(x.get("type")== "MFS_CASHOUT" and event_customer_id(x)==cid and in_window(x,60) for x in self.history)
        if name=="f.cash_max_45m":
            if aid is None:return MISSING
            values=[x.get("amount",0) for x in self.history if x.get("type")== "MFS_CASHOUT" and event_account(x)==aid and in_window(x,45)]
            return max(values,default=MISSING)
        if name=="f.cashouts_10m":
            return MISSING if aid is None else sum(x.get("type")== "MFS_CASHOUT" and event_account(x)==aid and in_window(x,10) for x in self.history)
        if name=="f.cp_senders_30m" or name=="f.payers_60m" or name=="f.senders_15m" or name=="f.senders_to_cp_60m":
            if cp is None:return MISSING
            mins={"f.cp_senders_30m":30,"f.payers_60m":60,"f.senders_15m":15,"f.senders_to_cp_60m":60}[name]
            xs=[x for x in self.history if x.get("type")== "TRANSFER" and (x.get("counterparty") or {}).get("account_id")==cp and in_window(x,mins)]
            values={event_account(x) for x in xs if event_account(x) is not None}
            if name in ("f.cp_senders_30m","f.senders_15m","f.senders_to_cp_60m") and e.get("type")=="TRANSFER" and aid is not None:values.add(aid)
            return len(values)
        if name=="f.cust_amt_60m":
            return MISSING if cid is None else sum(x.get("amount",0) for x in self.history if x.get("type")=="TRANSFER" and event_customer_id(x)==cid and in_window(x,60) and isinstance(x.get("amount"),int) and not isinstance(x.get("amount"),bool))
        if name=="f.dev_big_60m":
            return MISSING if device is None else sum(x.get("type") in ("TRANSFER","MFS_CASHOUT") and x.get("device_id")==device and x.get("amount",0)>=10000 and in_window(x,60) for x in self.history)
        if name=="f.dev_fail_30m":
            return MISSING if device is None else sum(x.get("type")== "LOGIN" and x.get("device_id")==device and x.get("success") is False and in_window(x,30) for x in self.history)
        if name=="f.dev_people_60m":
            if device is None:return MISSING
            return len({event_customer_id(x) for x in self.history if x.get("type") in ("LOGIN","TRANSFER") and x.get("device_id")==device and in_window(x,60) and event_customer_id(x) is not None})
        if name=="f.devices_60m":
            return MISSING if cid is None else len({x.get("device_id") for x in self.history if x.get("type")== "LOGIN" and event_customer_id(x)==cid and in_window(x,60) and x.get("device_id") is not None})
        if name=="f.failed_25m":
            return MISSING if cid is None else sum(x.get("type")== "LOGIN" and event_customer_id(x)==cid and x.get("success") is False and in_window(x,25) for x in self.history)
        m=re.fullmatch(r"f\.failed_logins_(20|30|45|60)m",name)
        if m:
            mins=int(m.group(1))
            return MISSING if cid is None else sum(x.get("type")== "LOGIN" and event_customer_id(x)==cid and x.get("success") is False and in_window(x,mins) for x in self.history)
        if name=="f.last_memo": return self._latest_memo(e,{"TRANSFER"})
        if name=="f.last_out_memo": return self._latest_memo(e,{"TRANSFER","MFS_CASHOUT"})
        if name=="f.last_reset_method": return self._latest_field(e,"PASSWORD_RESET","method")
        if name=="f.mins_since_device_change": return self._minutes_since_type(e,"DEVICE_CHANGE")
        if name=="f.mins_since_fail": return self._minutes_since_login(e,False)
        if name=="f.mins_since_login": return self._minutes_since_login(e,True)
        if name=="f.mins_since_out": return self._minutes_since(e,OUT_TYPES)
        if name=="f.mins_since_reset": return self._minutes_since_type(e,"PASSWORD_RESET")
        if name=="f.mins_since_sim_swap":
            swap=self._latest_before(e,"SIM_SWAP",customer=cid)
            return MISSING if swap is None else int((t-ts(swap["ts"])).total_seconds()//60)
        if name=="f.new_device": return self._latest_field(e,"DEVICE_CHANGE","new_device_id")
        if name=="f.out_cnt_60m":
            return MISSING if aid is None else sum(x.get("type") in OUT_TYPES and event_account(x)==aid and in_window(x,60) for x in self.history)
        m=re.fullmatch(r"f\.out_count_(10|15|20|25|30)m",name)
        if m:
            mins=int(m.group(1))
            return MISSING if aid is None else sum(x.get("type") in OUT_TYPES and event_account(x)==aid and in_window(x,mins) for x in self.history)
        if name=="f.out_new_sum_90m":
            return MISSING if aid is None else sum(x.get("amount",0) for x in self.history if x.get("type")== "TRANSFER" and event_account(x)==aid and (x.get("counterparty") or {}).get("first_seen") is None and in_window(x,90))
        if name=="f.out_sum_30m_inc":
            return MISSING if aid is None else sum(x.get("amount",0) for x in self.history if x.get("type") in OUT_TYPES and event_account(x)==aid and in_window(x,30)) + (e.get("amount",0) if e.get("type") in OUT_TYPES else 0)
        m=re.fullmatch(r"f\.out_sum_(15|30|60|90)m",name)
        if m:
            mins=int(m.group(1))
            return MISSING if aid is None else sum(x.get("amount",0) for x in self.history if x.get("type") in OUT_TYPES and event_account(x)==aid and in_window(x,mins))
        if name=="f.small_card_10m":
            return MISSING if card is None else sum(x.get("type")== "CARD_TXN" and x.get("card_id")==card and x.get("amount",0)<=100 and in_window(x,10) for x in self.history)
        if name=="f.tr_max_60m":
            if aid is None:return MISSING
            values=[x.get("amount",0) for x in self.history if x.get("type")== "TRANSFER" and event_account(x)==aid and in_window(x,60)]
            return max(values,default=MISSING)
        return facts.get(name,MISSING)

    def _count_out(self,e,win):
        t=ts(e["ts"]); a=event_account(e);return sum(x.get("type") in OUT_TYPES and event_account(x)==a and t-timedelta(minutes=win)<=ts(x["ts"])<=t for x in self.history)
    def _sum_out(self,e,win):
        t=ts(e["ts"]);a=event_account(e);return sum(x.get("amount",0) for x in self.history if x.get("type") in OUT_TYPES and event_account(x)==a and t-timedelta(minutes=win)<=ts(x["ts"])<=t)
    def _failed_count(self,e,win):
        t=ts(e["ts"]);c=event_customer_id(e);return sum(x.get("type")=="LOGIN" and event_customer_id(x)==c and x.get("success") is False and t-timedelta(minutes=win)<=ts(x["ts"])<=t for x in self.history)
    def _latest_before(self,e,typ,customer=None):
        t=ts(e["ts"]); xs=[x for x in self.history if x.get("type")==typ and (customer is None or event_customer_id(x)==customer) and ts(x["ts"])<t]
        return max(xs,key=lambda x:ts(x["ts"])) if xs else None
    def _latest_memo(self,e,types):
        t=ts(e["ts"]);a=event_account(e);xs=[x for x in self.history if x.get("type") in types and event_account(x)==a and ts(x["ts"])<t]
        x=max(xs,key=lambda x:ts(x["ts"])) if xs else None;return (x or {}).get("memo",MISSING)
    def _minutes_since(self,e,types):
        t=ts(e["ts"]);a=event_account(e);xs=[x for x in self.history if x.get("type") in types and event_account(x)==a and ts(x["ts"])<t]
        x=max(xs,key=lambda x:ts(x["ts"])) if xs else None;return MISSING if x is None else int((t-ts(x["ts"])).total_seconds()//60)
    def _minutes_since_login(self,e,success):
        t=ts(e["ts"]);c=event_customer_id(e);xs=[x for x in self.history if x.get("type")=="LOGIN" and event_customer_id(x)==c and x.get("success") is success and ts(x["ts"])<t]
        x=max(xs,key=lambda x:ts(x["ts"])) if xs else None;return MISSING if x is None else int((t-ts(x["ts"])).total_seconds()//60)
    def _minutes_since_type(self,e,typ):
        t=ts(e["ts"]);c=event_customer_id(e);xs=[x for x in self.history if x.get("type")==typ and event_customer_id(x)==c and ts(x["ts"])<t]
        x=max(xs,key=lambda x:ts(x["ts"])) if xs else None;return MISSING if x is None else int((t-ts(x["ts"])).total_seconds()//60)
    def _latest_field(self,e,typ,field):
        x=self._latest_before(e,typ,customer=event_customer_id(e));return MISSING if x is None else x.get(field,MISSING)
    def _beneficiary_age(self,e):
        cp=(e.get("counterparty") or {}).get("account_id"); item=self.last_beneficiary.get((event_customer_id(e),cp))
        if item is None:return MISSING
        return int((ts(e["ts"])-ts(item["ts"])).total_seconds()//60)

    def process(self,e):
        typ=e.get("type")
        if typ=="SESSION_START":
            if self.start_compile_failed:
                self.start_compile_failed=False
                return 422,{"error":"COMPILATION_FAILED"}
            return 200,{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
        if typ=="SESSION_END": self.closed=True;return 200,{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
        if typ=="RULES_UPDATE":
            try:self.ruleset=compile_ruleset(e.get("rules",{}));self.compile_failed=False
            except Exception:return 422,{"error":"COMPILATION_FAILED"}
            return 200,{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
        if typ=="ANALYST_VERDICT":return self._verdict(e)
        if typ in ("LOGIN","SIM_SWAP","DEVICE_CHANGE","PASSWORD_RESET","BENEFICIARY_ADD"):
            self._record_beneficiary(e)
            return 200,{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
        if typ not in MONEY_TYPES:return 400,{"error":"UNKNOWN_TYPE"}
        account_id=event_account(e);account=self.accounts.get(account_id)
        if not account:return 400,{"error":"UNKNOWN_ACCOUNT"}
        if typ=="TRANSFER" and e.get("rail")=="INTERNAL":
            recipient=(e.get("counterparty") or {}).get("account_id")
            if recipient not in self.accounts:return 400,{"error":"UNKNOWN_ACCOUNT"}
        amt=e.get("amount",0);money_in=typ in IN_TYPES
        if money_in:
            account["balance"]+=amt
            return 200,{"decision":"APPROVE","reason_codes":["NONE"],"matched_rules":[],"actions":[],"balance_after":account["balance"]}
        bal=account["balance"]
        if account["frozen"]:
            return 200,{"decision":"DECLINE","reason_codes":["ACCOUNT_FROZEN"],"matched_rules":[],"actions":[],"balance_after":bal}
        if bal<amt:
            return 200,{"decision":"DECLINE","reason_codes":["INSUFFICIENT_FUNDS"],"matched_rules":[],"actions":[],"balance_after":bal}
        if self.compile_failed or self.ruleset is None:
            return 422,{"error":"COMPILATION_FAILED"}
        facts=self._event_facts(e,account,bal)
        # Include only facts read by the enabled rules; unknown references
        # remain missing, as required by the keyword table.
        matched=[]; outcomes=[]; final=copy.deepcopy(self.ruleset["default"])
        for rule in self.ruleset["rules"]:
            if eval_cond(rule["condition"],facts):
                matched.append(rule);outcomes.append(rule)
                final=rule["outcome"]
                if rule["stop"]:break
        decision=final.get("decision","APPROVE");reason=final.get("reason","NONE")
        hour=ts(e["ts"]).strftime("%Y-%m-%d-%H")
        if decision=="HOLD" and self.hold_used[hour]>=self.hold_cap:
            decision="APPROVE";reason="HOLD_CAPACITY_EXCEEDED"
            reasons=["HOLD_CAPACITY_EXCEEDED"]
        else:
            reasons=[]
            for r in matched:
                reasons.append(r["outcome"].get("reason","NONE"))
            if not reasons:reasons=[reason]
            if decision=="HOLD":self.hold_used[hour]+=1
        actions=[]
        if decision=="DECLINE" and any(r["freeze"] and r["outcome"]["decision"]=="DECLINE" for r in outcomes):
            account["frozen"]=True;actions=[{"type":"FREEZE","account_id":account_id}]
        if decision=="APPROVE":account["balance"]-=amt
        elif decision=="HOLD":
            account["balance"]-=amt
            self.holds[e["seq"]]={"account_id":account_id,"amount":amt,"event":copy.deepcopy(e),"open":True}
        if decision=="APPROVE" and typ=="TRANSFER" and e.get("rail")=="INTERNAL":
            recipient=(e.get("counterparty") or {}).get("account_id")
            if recipient in self.accounts:self.accounts[recipient]["balance"]+=amt
        # Facts are the names referenced by rules, including currently missing facts.
        refs=[]
        for r in self.ruleset["rules"]:infer_fact_refs(r["condition"],refs)
        public={}
        for k in refs:
            if k.startswith("event.") or k.startswith("unknown."):
                continue
            if k.startswith("f.") or k in {
                "account.balance", "txn.hour", "txn.geo_is_home",
                "txn.amount_pct_of_monthly_avg", "counterparty.is_new",
                "counterparty.first_seen_days", "counterparty.confirmed_fraud",
                "counterparty.mins_since_beneficiary_add",
            }:
                public[k]=(None if facts.get(k,MISSING) is MISSING else facts[k])
        def explain_value(v):
            if v is True:return "true"
            if v is False:return "false"
            if v is None:return "null"
            return str(v)
        response={"decision":decision,"reason_codes":reasons,"matched_rules":[r["id"] for r in matched],"actions":actions,
                  "balance_after":account["balance"],"facts":public,
                  "explanation":f"{decision} by {','.join(r['id'] for r in matched) or 'default'} ({reason}); facts: "+", ".join(f"{k}={explain_value(v)}" for k,v in public.items())+"."}
        return 200,response

    def _record_beneficiary(self,e):
        if e.get("type")=="BENEFICIARY_ADD":
            b=e.get("beneficiary",{});self.last_beneficiary[(event_customer_id(e),b.get("account_id"))]=e

    def _verdict(self,e):
        seq=e.get("ref_seq")
        hold=self.holds.get(seq)
        verdict=e.get("verdict")
        original=next((x for x in reversed(self.history) if x.get("seq")==seq),None)
        if original and original.get("type")=="TRANSFER" and verdict=="FRAUD":
            self.fraud_payees.add((original.get("counterparty") or {}).get("account_id"))
        if hold and hold["open"] and verdict in ("FRAUD","LEGIT"):
            acc=self.accounts[hold["account_id"]]
            if verdict=="FRAUD":
                acc["balance"]+=hold["amount"];hold["open"]=False
                ev=hold["event"]
            else:
                hold["open"]=False
                ev=hold["event"]
                if ev.get("type")=="TRANSFER" and ev.get("rail")=="INTERNAL":
                    recipient=(ev.get("counterparty") or {}).get("account_id")
                    if recipient in self.accounts:self.accounts[recipient]["balance"]+=hold["amount"]
        return 200,{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}

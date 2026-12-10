"""HTTP API, session registry, and process entry point."""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .common import MONEY_TYPES, TYPE_ALIASES, ts
from .night import Night
from .validation import validate_event

LOG = logging.getLogger("nightwatch")


class Engine:
    def __init__(self):self.lock=threading.RLock();self.sessions={}
    def handle(self,e):
        # Valid JSON event must have the documented envelope.
        required=("session_id","seq","type","ts","received_at")
        for k in required:
            if k not in e or e[k] is None:return 400,{"error":"MISSING_FIELD"}
        if not isinstance(e["session_id"],str) or not isinstance(e["seq"],int) or isinstance(e["seq"],bool) or e["seq"]<1 or not isinstance(e["type"],str):return 400,{"error":"INVALID_FIELD"}
        try:ts(e["ts"])
        except Exception:return 400,{"error":"INVALID_FIELD"}
        try:
            if ts(e["received_at"]) < ts(e["ts"]):
                return 400,{"error":"INVALID_FIELD"}
        except Exception:
            return 400,{"error":"INVALID_FIELD"}
        if e["type"] in TYPE_ALIASES:
            e=copy.deepcopy(e);e["type"]=TYPE_ALIASES[e["type"]]
        sid=e["session_id"]
        error=validate_event(e)
        if error:return 400, {"error":error}
        known=MONEY_TYPES|{"SESSION_START","SESSION_END","RULES_UPDATE","ANALYST_VERDICT","LOGIN","SIM_SWAP","DEVICE_CHANGE","PASSWORD_RESET","BENEFICIARY_ADD"}
        if e["type"] not in known:return 400,{"error":"UNKNOWN_TYPE"}
        if e["type"]=="SESSION_START":
            if e["seq"]!=1:return 400,{"error":"INVALID_FIELD"}
            with self.lock:
                if sid not in self.sessions:
                    self.sessions[sid]=Night(e)
                n=self.sessions[sid]
        else:
            with self.lock:n=self.sessions.get(sid)
            if n is None:return 400,{"error":"UNKNOWN_SESSION"}
        # Basic event-specific validation before it enters the ordered history.
        typ=e["type"]
        if typ in MONEY_TYPES:
            if not isinstance(e.get("amount"),int) or isinstance(e.get("amount"),bool) or e["amount"]<=0:return 400,{"error":"INVALID_FIELD"}
            if not isinstance(e.get("customer"),dict) or not isinstance(e.get("account_id"),str):return 400,{"error":"MISSING_FIELD"}
            source=n.accounts.get(e["account_id"])
            if source is None:return 400,{"error":"UNKNOWN_ACCOUNT"}
            if source.get("owner")!=e["customer"].get("id"):return 400,{"error":"INVALID_FIELD"}
            if typ=="TRANSFER" and e.get("rail")=="INTERNAL":
                target=(e.get("counterparty") or {}).get("account_id")
                if target not in n.accounts:return 400,{"error":"UNKNOWN_ACCOUNT"}
        return n.submit(e)


ENGINE=Engine()


class Handler(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"
    def _send(self,status,obj):
        body=json.dumps(obj,separators=(",",":"),ensure_ascii=False).encode()
        self.send_response(status);self.send_header("Content-Type","application/json; charset=utf-8");self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
    def do_GET(self):
        if self.path.split("?",1)[0] == "/health":
            self._send(200,{"status":"ok"})
        else:self._send(404,{"error":"NOT_FOUND"})
    def do_POST(self):
        if self.path.split("?",1)[0] != "/decide":
            self._send(404,{"error":"NOT_FOUND"});return
        try:
            length=int(self.headers.get("Content-Length","0"))
            if length<=0 or length>2_000_000:raise ValueError()
            e=json.loads(self.rfile.read(length))
            if not isinstance(e,dict):raise ValueError()
        except Exception:
            self._send(400,{"error":"MALFORMED_JSON"});return
        try:
            status,body=ENGINE.handle(e);self._send(status,body)
        except Exception:
            LOG.exception("event processing failed")
            self._send(400,{"error":"INVALID_FIELD"})
    def log_message(self,fmt,*args):LOG.info("%s - %s",self.address_string(),fmt%args)


def main():
    host=os.getenv("HOST","0.0.0.0");port=int(os.getenv("PORT","8000"))
    server=ThreadingHTTPServer((host,port),Handler);server.daemon_threads=True
    LOG.warning("Night Watch listening on %s:%d",host,port)
    server.serve_forever()

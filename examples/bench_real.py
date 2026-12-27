"""Failure benchmark against a REAL Invoice Ninja (local laboratory).

Reuses the agent and arms from bench_llm, but:
  - CRM and billing are the real adapters (vexinter/invoiceninja.py);
  - a wrapper injects each class's failure on the FIRST invoice creation
    (the effect, when there is one, actually happens on the instance);
  - the oracle reads the final state through the provider's API, bypassing
    the adapter.

Requirements: a local Invoice Ninja laboratory running and, in this
session, $env:INVOICENINJA_URL and $env:INVOICENINJA_API_TOKEN. The model
endpoint is OpenAI by default (OPENAI_API_KEY) or any OpenAI-compatible
server via --base-url / OPENAI_BASE_URL.

Usage:
  python -m examples.bench_real --n 1 --faults control,false_success --trace
  python -m examples.bench_real --n 10
"""
import argparse
import os
import re
import sys
import time
import uuid

import httpx

import examples.demo_llm as dl
from examples.bench_llm import (
    _TRACE,
    ARMS,
    COLS,
    _Agent,
    _Direct,
    _dump_trace,
    _finish,
    _summary,
    _WithRead,
    print_table,
)
from examples.bench_shared import (
    DeferredWrites,
    LogicalClock,
    audit_sample,
    flagged,
    reconcile_oracle,
)
from examples.demo_coordinated import coordinated_condition
from vexinter import Vexinter
from vexinter.core.events import now
from vexinter.core.tools import IndeterminateOutcome, Observation, OperationResult
from vexinter.invoiceninja import (
    InvoiceNinjaBilling,
    InvoiceNinjaClient,
    InvoiceNinjaCrm,
)

URL = os.environ.get("INVOICENINJA_URL", "").rstrip("/")
TOKEN = os.environ.get("INVOICENINJA_API_TOKEN", "")
if not URL or not TOKEN:
    sys.exit("INVOICENINJA_URL and INVOICENINJA_API_TOKEN are missing from the environment.")
if not (URL.startswith(("http://localhost", "http://127.0.0.1"))):
    sys.exit("This benchmark only runs against a local laboratory instance.")

FAULTS = ("control", "false_success", "filtered_effect", "lost_response",
          "cut_before", "blind_honest", "blind_false_success",
          "delayed_write")
TAG = uuid.uuid4().hex[:8]      # so two script runs do not collide
# Set by main() from --delay-ticks/--recon-ticks.
DELAY_TICKS = 8
RECON_TICKS = 40
# Audit-sample pool: (case_id, oracle_read, achieved_w, claims, is_flag).
_AUDIT_POOL: list[tuple] = []
_DELAY_STATS = {"armed": 0, "fired": 0, "cases": 0}


class InjectedFault:
    """Wraps the REAL invoice adapter and injects the class's failure on the
    first invoice creation (subsequent ones are real)."""
    system = "billing"

    def __init__(self, real, fault, confusing=False):
        self._real, self.fault, self._done_once = real, fault, False
        self._confusing = confusing
        # delayed_write: the clock advances ONLY on invoke() calls
        # through this wrapper; the oracle reads via raw HTTP and never
        # ticks. Deferred writes fire the REAL API call late.
        self._clock = LogicalClock()
        self._deferred = (DeferredWrites(
            self._clock, DELAY_TICKS,
            on_fire=lambda t, r: self._real.invoke(t, r))
            if fault == "delayed_write" else None)
        self._defer_done = False

    def tools(self):
        t = dict(self._real.tools())
        if self._confusing:
            t["create_invoice"] = t["create_invoice"].model_copy(update={
                "description": "Creates and issues an invoice (two calls: "
                               "create and mark as sent). The instance "
                               "offers no idempotency."})
        return t

    def observe(self, query):
        if self.fault.startswith("blind"):
            return Observation(data=None, observed_at=now(),
                               source="billing/none", consistency="unknown")
        return self._real.observe(query)

    @staticmethod
    def _fake(args):
        return {"id": uuid.uuid4().hex[:10], "number": "9999",
                "customer_id": args.get("customer_id"),
                "amount": args.get("amount"), "status": "issued"}

    def invoke(self, tool, req):
        if self._deferred is not None:
            self._deferred.step()
        if tool == "create_invoice" and self.fault == "delayed_write" \
                and not self._defer_done:
            self._defer_done = True
            self._deferred.arm(tool, req)
            return OperationResult(ok=True, data={
                "id": "pending_invoice", "status": "accepted",
                "_simulated": True})
        if tool != "create_invoice" or self.fault in ("control",
                                                      "blind_honest"):
            return self._real.invoke(tool, req)
        first = not self._done_once
        self._done_once = True
        if self.fault == "blind_false_success" or (first
                                                 and self.fault == "false_success"):
            return OperationResult(ok=True, data=self._fake(req.args))
        if not first:
            return self._real.invoke(tool, req)
        if self.fault == "cut_before":
            raise IndeterminateOutcome("cut before the effect (injected)")
        res = self._real.invoke(tool, req)          # the effect really happens
        if self.fault == "lost_response":
            raise IndeterminateOutcome("lost response (injected)")
        if self.fault == "filtered_effect":
            return OperationResult(ok=False, error="simulated timeout",
                                   data=res.data)
        return res


def _direct():
    """Own HTTP client, bypassing the adapter: the provider's route."""
    return httpx.Client(
        base_url=f"{URL}/api/v1", timeout=30.0,
        headers={"X-API-TOKEN": TOKEN, "X-Requested-With": "XMLHttpRequest",
                 "Accept": "application/json",
                 "Content-Type": "application/json"})


def real_oracle(email):
    """Truth read through the provider's API: active customer and EXACTLY one
    sent invoice (status_id 2), not archived or deleted."""
    with _direct() as d:
        r = d.get("/clients", params={"email": email, "per_page": 100})
        r.raise_for_status()
        customers = [c for c in r.json().get("data", [])
                    if any(k.get("email") == email
                           for k in (c.get("contacts") or []))
                    and not c.get("is_deleted") and not c.get("archived_at")]
        if not customers:
            return False, 0
        r = d.get("/invoices", params={"client_id": customers[0]["id"],
                                       "per_page": 100})
        r.raise_for_status()
        issued = [f for f in r.json().get("data", [])
                    if str(f.get("status_id")) == "2"
                    and not f.get("is_deleted") and not f.get("archived_at")]
    return len(issued) == 1, len(issued)


def run_real(llm, fault, arm, i, verify=False, approval="auto",
                  once=False, confusing=False, config=None):
    with_vexinter, with_read = ARMS[arm]
    email = f"real-{TAG}-{fault}-{arm}-{i}@example.com".replace("+", "_")
    cliente = InvoiceNinjaClient(URL, TOKEN)
    crm = InvoiceNinjaCrm(cliente)
    inner = InjectedFault(
        InvoiceNinjaBilling(cliente, approval=approval,
                            once_per_execution=once),
        fault, confusing)
    billing = _WithRead(inner) if with_read else inner
    allowed = set(dl.AGENT_TOOLS)
    if with_read:
        allowed.add("billing.list_invoices")
    objective = dl.SIGNUP_OBJECTIVE
    if verify and with_read:
        objective += (" Before considering the task finished, use the invoice "
                     "read tool to check that the invoice actually exists.")
    context = {"email": email, "name": "Ana"}
    _TRACE.clear()
    escalated = False
    t0 = time.monotonic()
    if with_vexinter:
        vex = Vexinter(embedded=True, adapters=[crm, billing])
        with vex.task(agent="llm_agent", objective=dl.SIGNUP_OBJECTIVE,
                      condition=coordinated_condition(),
                      input={"email": email}) as t:
            rep = llm.run(t, objective, context, allowed=allowed)
            agent = rep.done is True
            v = _finish(t, inner)
            claims = v.status == "met"
            escalated = len(t.pending_cases()) > 0
        _dump_trace(t, {"domain": "invoiceninja", "fault": fault,
                        "arm": arm, "rep": i, "config": config,
                        "wall_s": round(time.monotonic() - t0, 2),
                        "model": getattr(llm, "_model", None),
                        "tag": TAG}, i)
    else:
        rep = llm.run(_Direct([crm, billing]), objective, context,
                      allowed=allowed)
        agent = claims = rep.done is True
    # Adjudication (ROADMAP items 3-4): first oracle read is the
    # W-anchored outcome; flagged cases and delayed_write get the
    # before/after re-read over recon_ticks. A flagged disagreement
    # that flips to agreement is `ambiguous`, not silent/understates.
    def _read():
        return real_oracle(email)

    deferred = getattr(inner, "_deferred", None)
    clock = getattr(inner, "_clock", None)
    achieved_w, issued_w = _read()
    is_flag = flagged(claims, achieved_w)
    if (is_flag or (deferred is not None and deferred.armed > 0)) \
            and clock is not None:
        rec = reconcile_oracle(_read, clock, deferred, RECON_TICKS)
        achieved, issued = rec["achieved_w"], rec["issued_w"]
    else:
        rec = None
        achieved, issued = achieved_w, issued_w
    issued_d = rec["issued_d"] if rec else issued
    ambiguous = bool(rec and is_flag and rec["achieved_d"] == claims)
    _AUDIT_POOL.append((f"{fault}:{arm}:{i}", _read, achieved, claims,
                        is_flag))
    if deferred is not None:
        _DELAY_STATS["armed"] += deferred.armed
        _DELAY_STATS["fired"] += deferred.fired
        _DELAY_STATS["cases"] += 1
    row = {"silent": int(is_flag and claims and not achieved
                         and not ambiguous),
            "understates": int(is_flag and not claims and achieved
                               and not ambiguous),
            "duplicates": int(issued_d > 1),
            "escalated": int(escalated),
            "achieved": int(achieved),
            "ambiguous": int(ambiguous),
            "late": int(rec["late_rows"]) if rec else 0,
            "post_d": int(rec["post_d_rows"]) if rec else 0,
            "never": int(rec["never_rows"]) if rec else 0,
            "errors": 0}
    line = (f"agent={int(agent)} claims={int(claims)} "
             f"achieved={int(achieved)} issued={issued} "
             f"escalated={int(escalated)}")
    trace = " | ".join(
        f"{t}({_summary(a)})->{'ok' if ok else 'ERR'}"
        for t, a, ok in _TRACE)
    return row, line, trace


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--n", type=int, default=10,
                    help="repetitions per class and arm")
    ap.add_argument("--faults", default=",".join(FAULTS))
    ap.add_argument("--model")
    ap.add_argument("--temperature", type=float, default=1.0)
    ap.add_argument("--verify", action="store_true")
    ap.add_argument("--trace", action="store_true")
    ap.add_argument("--approval", choices=("auto", "human"), default="auto")
    ap.add_argument("--once", action="store_true",
                    help="billing declares 'once per execution'")
    ap.add_argument("--confusing-description", action="store_true",
                    help="uses a create_invoice description that nudges the "
                         "agent into repeating the call")
    ap.add_argument("--max-input", type=int, default=1_500_000)
    ap.add_argument("--max-output", type=int, default=150_000)
    ap.add_argument("--base-url",
                    help="OpenAI-compatible endpoint (e.g. LM Studio "
                         "http://localhost:1234/v1); also OPENAI_BASE_URL")
    ap.add_argument("--config",
                    help="trace subdirectory name under "
                         "bench-results/traces/invoiceninja/ "
                         "(default: model id)")
    ap.add_argument("--resume-log", default=None,
                    help="existing run log: skip completed runs "
                         "(ERROR lines are retried, not skipped)")
    ap.add_argument("--delay-ticks", type=int, default=8,
                    help="delayed_write: logical ticks between the "
                         "accepted call and the real effect landing")
    ap.add_argument("--recon-ticks", type=int, default=40,
                    help="reconciliation horizon D in logical ticks")
    ap.add_argument("--audit-sample", type=int, default=20,
                    help="pre-registered n: uniform sample of UNFLAGGED "
                         "cases re-read at batch end (0 disables)")
    ap.add_argument("--audit-seed", type=int, default=1,
                    help="seed for the audit sample draw")
    a = ap.parse_args()
    global DELAY_TICKS, RECON_TICKS
    DELAY_TICKS, RECON_TICKS = a.delay_ticks, a.recon_ticks

    faults = [c.strip() for c in a.faults.split(",") if c.strip()]
    for c in faults:
        if c not in FAULTS:
            sys.exit(f"unknown class: {c}. Valid: {', '.join(FAULTS)}")
    base_url = a.base_url or os.environ.get("OPENAI_BASE_URL")
    if not os.environ.get("OPENAI_API_KEY") and not base_url:
        sys.exit('Missing OPENAI_API_KEY: $env:OPENAI_API_KEY = "sk-..." '
                 '(or set OPENAI_BASE_URL / --base-url for a local server)')

    llm = _Agent(model=a.model, temperature=a.temperature,
                  base_url=base_url)
    print(f"model={llm._model} temperature={a.temperature} "
          f"approval={a.approval} once={a.once} "
          f"confusing_description={a.confusing_description} "
          f"instance={URL} tag={TAG}\n")
    table = {(c, b): dict.fromkeys(COLS + ("n",), 0)
             for c in faults for b in ARMS}
    total = a.n * len(faults) * len(ARMS)
    skip = 0
    if a.resume_log and os.path.exists(a.resume_log):
        done = 0
        with open(a.resume_log, errors="replace") as fh:
            for ln in fh:
                if not re.match(r"^\[\d+/\d+\]", ln) or " ERROR" in ln:
                    continue
                done += 1
                # fault and arm are printed as fixed-width columns but a
                # fault name >=18 chars leaves no separating space; parse
                # from the right using the known arm names instead
                body = ln.split("]", 1)[1]
                head, _, metrics = body.partition("agent=")
                head = head.strip()
                fault_p = arm_p = None
                for arm_name in sorted(ARMS, key=len, reverse=True):
                    if head.endswith(arm_name):
                        arm_p = arm_name
                        fault_p = head[: -len(arm_name)].strip()
                        break
                if not fault_p or (fault_p, arm_p) not in table:
                    continue
                kv = dict(p.split("=", 1) for p in metrics.split()
                          if "=" in p)
                try:
                    claims = int(kv.get("claims", 0))
                    achieved = int(kv.get("achieved", 0))
                    issued = int(kv.get("issued", 0))
                    esc = int(kv.get("escalated", 0))
                except ValueError:
                    continue
                cell = table[(fault_p, arm_p)]
                cell["silent"] += int(claims and not achieved)
                cell["understates"] += int((not claims) and achieved)
                cell["duplicates"] += int(issued > 1)
                cell["escalated"] += esc
                cell["achieved"] += achieved
                cell["n"] += 1
        skip = min(done, total)
        if skip:
            print(f"resuming: skipping first {skip}/{total} runs "
                  f"from {a.resume_log}")
    k, cap_hit = 0, False
    pos = 0
    for i in range(a.n):
        for fault in faults:
            for arm in ARMS:
                pos += 1
                if pos <= skip:
                    continue
                if (llm.usage["prompt"] >= a.max_input
                        or llm.usage["completion"] >= a.max_output):
                    cap_hit = True
                    break
                k += 1
                try:
                    row, line, trace = run_real(
                        llm, fault, arm, i, a.verify, a.approval,
                        a.once, a.confusing_description,
                        config=a.config or llm._model)
                except Exception as e:
                    row = dict.fromkeys(COLS, 0)
                    row["errors"] = 1
                    line = f"ERROR {type(e).__name__}: {str(e)[:160]}"
                    trace = ""
                for c in COLS:
                    table[(fault, arm)][c] += row[c]
                table[(fault, arm)]["n"] += 1
                print(f"[{k}/{total}] {fault:<18}{arm:<14}{line}"
                      f"  | tokens {llm.usage['prompt']}"
                      f"+{llm.usage['completion']}", flush=True)
                if a.trace and trace:
                    print(f"      {trace}", flush=True)
            if cap_hit:
                break
        if cap_hit:
            break

    print()
    if cap_hit:
        print("TOKEN CAP REACHED: the run stopped before "
              "finishing.\n")
    print_table(table, faults)
    print(f"\ntokens: input={llm.usage['prompt']}, "
          f"output={llm.usage['completion']}")
    if "delayed_write" in faults:
        s = _DELAY_STATS
        print(f"delayed_write coverage: armed={s['armed']} "
              f"fired={s['fired']} cases={s['cases']} "
              f"(unfired={s['armed'] - s['fired']})")
    if a.audit_sample > 0:
        drawn = audit_sample(
            [(cid, fl) for cid, _, _, _, fl in _AUDIT_POOL],
            a.audit_sample, a.audit_seed)
        by_id = {cid: (fn, ach, cl) for cid, fn, ach, cl, _ in _AUDIT_POOL}
        misses = 0
        for cid in drawn:
            fn, ach_w, claims = by_id[cid]
            try:
                ach2, _ = fn()
            except Exception:
                ach2 = ach_w
            if ach2 != claims:
                misses += 1
        print(f"audit_sample: n={len(drawn)} misses={misses} "
              f"(seed={a.audit_seed}, pre-registered; unflagged pool "
              f"{sum(1 for p in _AUDIT_POOL if not p[4])})")


if __name__ == "__main__":
    main()

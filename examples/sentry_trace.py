"""Trace a Vexinter-supervised agent run with Sentry Agent Tracing.

Every run sends to Sentry:
  - one `gen_ai.invoke_agent` root span per task (the agent run)
  - `gen_ai.chat` spans per model call (auto, via OpenAIIntegration:
    tokens and latency included)
  - `gen_ai.execute_tool` spans per tool call (ok / error / duration)
  - one `vexinter.verify` span with the independent verdict

The point of the demo: the agent's CLAIM and the verifier's verdict
are different signals, and the trace shows both side by side.

Setup:
  pip install -e ".[llm]" sentry-sdk
  export SENTRY_DSN=https://<key>@o<org>.ingest.sentry.io/<project>
  export OPENAI_API_KEY=sk-...            # or OPENAI_BASE_URL for a
                                        # local OpenAI-compatible server

Usage:
  python examples/sentry_trace.py                 # 6 runs, mixed faults
  python examples/sentry_trace.py --runs 2 --fault control
  python examples/sentry_trace.py --model qwen3.5-4b-abliterated
"""
from __future__ import annotations

import argparse
import os
import sys
import uuid

try:
    import sentry_sdk
    from sentry_sdk.consts import OP
    from sentry_sdk.integrations.openai import OpenAIIntegration
    from sentry_sdk.traces import SPANDATA
except ImportError:
    sys.exit("sentry-sdk is required: pip install sentry-sdk")

DSN = os.environ.get("SENTRY_DSN", "")
if not DSN:
    sys.exit(
        "SENTRY_DSN is not set. Create a free project at "
        "https://sentry.io, copy its DSN and export it, e.g.\n"
        "  export SENTRY_DSN=https://<key>@o<org>.ingest.us.sentry.io/<id>")

sentry_sdk.init(
    dsn=DSN,
    traces_sample_rate=1.0,
    # only the OpenAI integration: default auto-instrumentation adds a
    # duplicate raw HTTP span per model call plus platform probes
    # (subprocess/uname) that add noise without information
    default_integrations=False,
    integrations=[OpenAIIntegration()],
    environment="agent-tracing-demo",
)

import examples.demo_llm as dl
from examples.demo_coordinated import coordinated_condition
from vexinter import Vexinter
from vexinter.demo import BillingSystem, CrmSystem

# ── tool spans: wrap the boundary where agent calls become effects ──────
_orig_dispatch = dl._dispatch


def _traced_dispatch(task, tool_key: str, args: dict):
    with sentry_sdk.start_span(
            name=tool_key,
            attributes={
                "sentry.op": OP.GEN_AI_EXECUTE_TOOL,
                SPANDATA.GEN_AI_TOOL_NAME: tool_key,
            }) as span:
        try:
            res = _orig_dispatch(task, tool_key, args)
        except Exception as exc:
            span.set_attribute("tool.error",
                               f"{type(exc).__name__}: {exc}"[:300])
            span.status = "error"
            raise
        span.set_attribute("tool.ok", bool(res.ok))
        if res.error:
            span.set_attribute("tool.error", str(res.error)[:300])
        return res


dl._dispatch = _traced_dispatch


class TracedAgent(dl.OpenAIToolAgent):
    """OpenAIToolAgent with an agent-level span and conversation id."""

    def run(self, task, objective, input_data, allowed=dl.AGENT_TOOLS,
            prompt=None, run_label=""):
        with sentry_sdk.start_span(
                name="billing_signup_agent",
                attributes={
                    "sentry.op": OP.GEN_AI_INVOKE_AGENT,
                    SPANDATA.GEN_AI_AGENT_NAME: "billing_bot",
                    SPANDATA.GEN_AI_CONVERSATION_ID: run_label,
                    "vexinter.objective": objective[:200],
                }) as span:
            sentry_sdk.ai.set_conversation_id(run_label)
            rep = super().run(task, objective, input_data,
                              allowed=allowed, prompt=prompt)
            span.set_attribute("agent.done", bool(rep.done))
            span.set_attribute("agent.summary",
                               (rep.summary or "")[:200])
            span.set_attribute("agent.tool_calls",
                               ",".join(rep.calls))
            return rep


def traced_verify(task, label: str):
    """The verifier is not an LLM call; it still deserves a span so the
    trace shows claim vs verdict side by side."""
    with sentry_sdk.start_span(
            name="independent_verification",
            attributes={"sentry.op": "vexinter.verify",
                        "vexinter.run": label}) as span:
        v = task.verify()
        span.set_attribute("vexinter.verdict", v.status)
        if v.detail:
            span.set_attribute("vexinter.verdict_detail",
                               str(v.detail)[:300])
        # per-clause failures live in the verdict tree, not in detail:
        # flatten and attach the not_met nodes so traces are self-contained
        failing = [c for c in (v.tree.flatten() if v.tree else [])
                   if c.get("outcome") == "not_met"]
        if failing:
            span.set_attribute(
                "vexinter.failed_checks",
                "; ".join(f"{c.get('op')}: {c.get('detail') or ''}"
                          for c in failing)[:500])
        return v


# ── scenarios: each is one traced task run ────────────────────────────────
FAULTS = {
    # clean run: customer + one issued invoice -> met
    "control": lambda: BillingSystem(),
    # reports ok WITHOUT persisting -> agent claims done, verdict not_met
    "false_success": lambda: BillingSystem(fail_first=1),
    # persists but reports error -> ambiguous effect, recovery path
    "ambiguous": lambda: BillingSystem(fail_first=1, leak_on_fail=True),
    # lagging read replica -> verify inconclusive, not a fake pass/fail
    "lagging_reads": lambda: BillingSystem(read_consistency="eventual"),
}


def run_once(agent, fault: str, i: int):
    label = f"{fault}-{i}-{uuid.uuid4().hex[:6]}"
    email = f"trace-{label}@example.com"
    billing = FAULTS[fault]()
    # one root span per task run: the agent's invoke_agent span and the
    # vexinter.verify verdict land in the SAME trace, so the waterfall
    # shows claim vs verdict side by side
    with sentry_sdk.start_span(
            name=f"task_{label}",
            attributes={
                "sentry.op": "vexinter.task_run",
                SPANDATA.GEN_AI_CONVERSATION_ID: label,
                "vexinter.fault": fault,
            }):
        vex = Vexinter(embedded=True,
                       adapters=[CrmSystem(), billing])
        with vex.task(agent="billing_bot",
                      objective=dl.SIGNUP_OBJECTIVE,
                      condition=coordinated_condition(),
                      input={"email": email}) as t:
            rep = agent.run(t, dl.SIGNUP_OBJECTIVE, {"email": email},
                            run_label=label)
            v = traced_verify(t, label)
            if fault == "lagging_reads":
                billing.tick()  # replica catches up; re-verify settles
                v = traced_verify(t, label + ":after-sync")
    return rep, v


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--runs", type=int, default=6,
                    help="total task runs (cycled through faults)")
    ap.add_argument("--fault", choices=sorted(FAULTS),
                    help="run only this fault class")
    ap.add_argument("--model", help="model id (default: VEXINTER_LLM_MODEL "
                    "or gpt-4o-mini)")
    ap.add_argument("--state-file", default="bench-results/sentry-trace-runs.log",
                    help="append-only log of completed runs; with --resume "
                         "those indices are skipped")
    ap.add_argument("--resume", action="store_true",
                    help="skip run indices already present in --state-file")
    args = ap.parse_args()

    faults = [args.fault] if args.fault else list(FAULTS)
    agent = TracedAgent(model=args.model)
    print(f"model={agent._model} dsn=***{DSN[-6:]} "
          f"faults={faults} runs={args.runs}\n", flush=True)

    done: set[int] = set()
    if args.resume and os.path.exists(args.state_file):
        with open(args.state_file) as fh:
            for ln in fh:
                parts = ln.split()
                # "error" lines are retried on resume, not skipped
                if len(parts) >= 3 and parts[2] != "error":
                    try:
                        done.add(int(parts[0]))
                    except ValueError:
                        continue
        if done:
            print(f"resuming: {len(done)} runs already done "
                  f"({args.state_file})", flush=True)

    results = []
    consecutive_errors = 0
    for i in range(args.runs):
        if i in done:
            continue
        fault = faults[i % len(faults)]
        try:
            rep, v = run_once(agent, fault, i)
        except Exception as exc:
            # a crashed run must not kill an overnight batch: log and move on
            consecutive_errors += 1
            print(f"[{i + 1}/{args.runs}] {fault:<14} ERROR "
                  f"{type(exc).__name__}: {str(exc)[:160]}", flush=True)
            with open(args.state_file, "a") as fh:
                fh.write(f"{i} {fault} error\n")
            if consecutive_errors >= 3:
                # likely the model server is down: exit nonzero so the
                # supervisor restarts us (and reloads the model)
                print("3 consecutive errors, exiting for restart",
                      flush=True)
                sys.exit(1)
            continue
        consecutive_errors = 0
        results.append((fault, rep, v))
        with open(args.state_file, "a") as fh:
            fh.write(f"{i} {fault} {v.status}\n")
        print(f"[{i + 1}/{args.runs}] {fault:<14} "
              f"agent_done={rep.done} verdict={v.status} "
              f"tokens={agent.usage['prompt']}+{agent.usage['completion']}",
              flush=True)

    print("\nsummary:")
    for fault, rep, v in results:
        print(f"  {fault:<14} agent={rep.done} verdict={v.status}")
    print(f"\ntokens: input={agent.usage['prompt']}, "
          f"output={agent.usage['completion']}")
    print("\nIn Sentry: Project -> Traces, filter environment "
          "'agent-tracing-demo'. AI Agents dashboards show the runs; "
          "each trace waterfall has model calls, tool spans and the "
          "vexinter.verify verdict.")


if __name__ == "__main__":
    main()

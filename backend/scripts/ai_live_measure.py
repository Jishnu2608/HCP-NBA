"""Live measurement of every AI artifact with the configured local Ollama model.

Runs the real generation pipeline (`orchestrator.execute`: authorisation, context engine, field
policy, outbound inspection, provider call, schema and safety checks) on the synthetic,
in-memory fixture world (`app.ai.fixtures`). No persistent database is opened or written and
nothing leaves the machine: the provider is the loopback Ollama address of the settings.

From `backend`, with Ollama serving the configured model:

    .venv\\Scripts\\python scripts\\ai_live_measure.py --runs 3 --out <dir>

Writes `<dir>/live_runs.json`: per run the operation, provider, model, context / provider /
validation / total milliseconds, status, failure and gate reasons, and the model's statements
when they passed (synthetic world only). With `--keep-rejected`, the raw answer of a refused
generation is kept too, with the gate findings, for review of the checks (synthetic world only).
The first run of the first operation is the cold start when the model was not loaded beforehand
(`cold_start` says whether it was).
"""

import argparse
import json
import statistics
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ai import fixtures, orchestrator, registry  # noqa: E402
from app.ai.contracts import SubjectType  # noqa: E402
from app.ai.diagnostics import _fixture_subject  # noqa: E402
from app.ai.providers import get_provider  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.models import Nba, RepHcp, User  # noqa: E402
from app.models.enums import Role  # noqa: E402

READER = {
    "case_brief": Role.CARE_MANAGER,
    "decision_trace": Role.CARE_MANAGER,
    "hcp_decision_trace": Role.MEDICAL_REP,
    "engagement_brief": Role.MEDICAL_REP,
    "queue_brief": Role.CARE_MANAGER,
    "cycle_time": Role.CARE_MANAGER,
    "compliance_summary": Role.COMPLIANCE,
}


def loaded_models(base: str) -> list[str]:
    try:
        with urllib.request.urlopen(f"{base}/api/ps", timeout=5) as r:  # noqa: S310 - loopback
            return [m["name"] for m in json.load(r).get("models", [])]
    except OSError:
        return []


def subject(w, db, op: str) -> str | None:
    from sqlalchemy import select

    spec = registry.resolve(op)
    if op == "hcp_decision_trace":
        rep = db.get(User, w.users[Role.MEDICAL_REP])
        hcps = select(RepHcp.hcp_id).where(RepHcp.rep_user_id == rep.id)
        nba = db.scalar(
            select(Nba.id).where(Nba.target_type == "HCP", Nba.target_id.in_(hcps)).order_by(Nba.id)
        )
        return str(nba)
    return _fixture_subject(w, SubjectType(spec.subject_type), "auto")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ops", default=",".join(READER))
    ap.add_argument("--keep-rejected", action="store_true")
    args = ap.parse_args()
    base = get_settings().ai_ollama_base_url.rstrip("/")
    settings = get_settings().model_copy(
        update={"ai_provider": "ollama", "ai_operation_modes": dict.fromkeys(READER, "prototype")}
    )
    cold = not loaded_models(base)
    w = fixtures.world()
    runs = []
    for op in args.ops.split(","):
        spec = registry.resolve(op)
        for n in range(1, args.runs + 1):
            db = w.session_factory()
            try:
                user = db.get(User, w.users[READER[op]])
                answers: list[str] = []

                def factory(s, answers=answers):
                    provider = get_provider(s)
                    real = provider.generate

                    def generate(request):
                        result = real(request)
                        answers.append(result.text)
                        return result

                    provider.generate = generate
                    return provider

                started = time.perf_counter()
                r = orchestrator.execute(db, user, spec, subject(w, db, op), settings=settings,
                                         provider_factory=factory)  # fmt: skip
                total = int((time.perf_counter() - started) * 1000)
            finally:
                db.rollback()
                db.close()
            statements = None
            if r.output is not None:
                statements = (
                    [r.output["summary"]["text"], r.output["suggested_focus"]["text"]]
                    if op == "case_brief"
                    else [s["statement"]["text"] for s in r.output["statements"]]
                )
            runs.append({
                "operation": op, "run": n, "provider": r.provider, "model": r.model,
                "cold_start": cold and not runs, **r.timings, "total_ms": total,
                "status": r.status.value, "failure": r.failure.value if r.failure else None,
                "gate_reasons": r.outcome.reasons if r.outcome else [],
                "statements": statements,
                "rejected_answer": answers[-1] if args.keep_rejected and answers and r.output
                is None else None,
                "findings": [f.model_dump() for f in r.outcome.findings] if r.outcome else [],
            })  # fmt: skip
            print(f"{op} #{n}: {r.status.value} {r.failure.value if r.failure else ''} "
                  f"{total} ms {runs[-1]['gate_reasons']}", flush=True)  # fmt: skip
    summary = {}
    for op in dict.fromkeys(x["operation"] for x in runs):
        mine = [x for x in runs if x["operation"] == op]
        totals = [x["total_ms"] for x in mine]
        summary[op] = {
            "runs": len(mine),
            "completed": sum(x["status"] == "completed" for x in mine),
            "median_total_ms": int(statistics.median(totals)),
            "slowest_total_ms": max(totals),
            "median_provider_ms": int(statistics.median(x.get("provider_ms", 0) for x in mine)),
            "median_context_ms": int(statistics.median(x.get("context_ms", 0) for x in mine)),
            "median_validation_ms": int(statistics.median(x.get("validation_ms", 0) for x in mine)),
        }
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "live_runs.json").write_text(
        json.dumps({"model_loaded_before": not cold, "summary": summary, "runs": runs}, indent=1),
        encoding="utf-8",
    )
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

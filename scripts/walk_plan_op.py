"""ae({op:"walk_plan"}) · bridge to the on-page Asimov walker (ae.walk/0.1).

Delegates to scripts/walk_plan.py — the same module shipped as the standalone
Hermes plugin LutheranInstitute/asimov-walker/hermes (tool `walk_plan`). Plans chain
into the unified ae ledger unless HERMES_WALKER_LEDGER is set.

  ae({"op":"walk_plan", "digest": <viewport_dom output>, "goal": "…"})
  ae({"op":"walk_plan", "endpoint":"http://127.0.0.1:9222", "match":"…", "goal":"…"})   # viewport_dom, then plan
  ae({"op":"walk_plan", "url":"https://…", "goal":"…"})                                  # one read-only GET
  ae({"op":"walk_plan", "action":"seal"|"check"|"record"|"chain", "plan":…, "decision":…})

Read-only: no clicks, no typing, no network writes, no model calls. The page runs a
plan only after a human press-and-hold. El agente propone. El humano comprueba y decide.
"""
import json, os, subprocess, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import walk_plan as wp  # noqa: E402

if not os.environ.get("HERMES_WALKER_LEDGER"):
    home = Path(os.environ.get("HERMES_HOME", Path.home() / ".hermes"))
    os.environ["HERMES_WALKER_LEDGER"] = os.environ.get("HERMES_AE_LEDGER", str(home / "ae-receipts.jsonl"))


def main():
    args = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}
    action = args.get("action") or "plan"
    try:
        if action == "plan":
            digest = args.get("digest")
            if digest is None and args.get("endpoint"):
                vd = {k: args[k] for k in ("endpoint", "match", "selector") if args.get(k)}
                p = subprocess.run([sys.executable, str(HERE / "viewport_dom.py"), json.dumps(vd)],
                                   capture_output=True, text=True, timeout=90)
                digest = json.loads(p.stdout.strip().splitlines()[-1])
                if not digest.get("success"):
                    raise RuntimeError("viewport_dom failed: " + str(digest.get("dom", {}).get("error", "")))
            out = wp.make_plan(digest=digest, url=args.get("url"), goal=args.get("goal") or "")
        elif action == "seal":
            out = wp.reseal(args.get("plan"))
        elif action == "check":
            plan = args.get("plan")
            plan = json.loads(plan) if isinstance(plan, str) else plan
            errs = wp.validate(plan)
            out = {"success": not errs, "errors": errs}
        elif action == "record":
            out = wp.record_decision(args.get("plan"), args.get("decision"))
        elif action == "chain":
            out = wp.verify_chain()
        else:
            out = {"success": False, "error": f"unknown action {action!r}"}
    except Exception as e:
        out = {"success": False, "error": f"{type(e).__name__}: {e}"}
    out.setdefault("authority", "HUMAN://ROOT")
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()

"""Prints the latest executions of Lead Engine workflows with per-node status (debug helper)."""
import sys
from n8n_api import n8n
limit = int(sys.argv[1]) if len(sys.argv) > 1 else 3
wf = {w["id"]: w["name"] for w in n8n("GET", "/workflows?limit=100")["data"]}
for e in n8n("GET", f"/executions?limit={limit}&includeData=true")["data"]:
    name = wf.get(e["workflowId"], e["workflowId"])
    if "Lead Engine" not in name: continue
    print(f"\n#{e['id']} {name} status={e['status']} {e.get('startedAt','')[:19]}")
    rd = (e.get("data") or {}).get("resultData", {})
    if rd.get("error"): print("  ERROR:", rd["error"].get("message"), "|", (rd["error"].get("description") or "")[:300])
    for node, runs in rd.get("runData", {}).items():
        r = runs[-1]
        items = sum(len(x or []) for x in (r.get("data", {}).get("main") or []))
        err = r.get("error", {}).get("message", "") if r.get("error") else ""
        print(f"  {node:38s} items={items} {('ERR '+err)[:200] if err else ''}")

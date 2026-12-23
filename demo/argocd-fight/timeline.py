"""Show each self-heal and the wait Argo CD chose after it.

Usage: kubectl -n argocd logs argocd-application-controller-0 | python3 timeline.py
"""

import json
import re
import sys
from datetime import datetime

start = healed = None
for line in sys.stdin:
    try:
        entry = json.loads(line)
    except ValueError:
        continue
    text, when = entry.get("msg", ""), entry.get("time")
    if text.startswith("Partial sync operation") and text.endswith("succeeded"):
        healed = datetime.fromisoformat(when)
        start = start or healed
    elif healed and (wait := re.search(r"already attempted sync .*retrying in ([\dhms.]+)\)", text)):
        print(f"{(healed - start).seconds:5}s  replicas set back to 2, next attempt in {wait[1]}")
        healed = None

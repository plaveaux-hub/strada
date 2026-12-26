"""Probe: does the local Ollama model detect signals in an obvious passage, with and without the
JSON-array constraint STRADA uses? Read-only: no database access, only HTTP calls to Ollama.

    python tools\\ollama_signal_probe.py [model]
"""
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx

from core.pipeline._anthropic import _ARRAY_SCHEMA
from core.pipeline.signal_service import NODE_DETECTION_SYSTEM_PROMPT, NODE_DETECTION_USER_PROMPT
from core.ai_json import JSON_INVALID, safe_json_field

MODEL = sys.argv[1] if len(sys.argv) > 1 else "qwen3-strada"
PASSAGE = ("From: Didier Haquette (Head of Maintenance)\nTo: Steering committee\nDate: 27 April 2021\n\n"
           "The executive committee approved yesterday a budget of 1.2 M EUR for the Master Data Management "
           "programme. Our equipment master data is unreliable: 30 % of the work orders are raised against "
           "duplicated or obsolete asset records, which delays repairs. The MDM platform go-live is planned for "
           "Q3 2021; the main risk is the lack of a named data owner for asset data.")

system = NODE_DETECTION_SYSTEM_PROMPT.format(glossary_json="[]", skos_intermap_section="", existing_nodes_json="[]",
                                             active_dc_json="[]", available_dc_json="[]")
user = NODE_DETECTION_USER_PROMPT.format(doc_title="Steering committee e-mail", doc_dating="written 2021-04",
                                         page=1, passage_text=PASSAGE, enriched_context="")

for label, fmt in (("array schema (what STRADA sends)", _ARRAY_SCHEMA), ("no constraint", None)):
    body = {"model": MODEL, "stream": False, "think": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"num_ctx": 7168, "num_predict": 1500, "temperature": 0.2}}
    if fmt is not None:
        body["format"] = fmt
    t = time.time()
    r = httpx.post("http://localhost:11434/api/chat", json=body, timeout=600).json()
    if "error" in r:
        body.pop("think")
        r = httpx.post("http://localhost:11434/api/chat", json=body, timeout=600).json()
    text = (r.get("message") or {}).get("content", r.get("error", ""))
    n_out, ev = r.get("eval_count", 0), (r.get("eval_duration") or 1) / 1e9
    pe, pd = r.get("prompt_eval_count", 0), (r.get("prompt_eval_duration") or 1) / 1e9
    print(f"\n=== {label}: {time.time() - t:.1f} s — prompt {pe} tok ({pe / pd:.0f} tok/s), "
          f"answer {n_out} tok ({n_out / ev:.1f} tok/s)")
    sig = safe_json_field(text, default=JSON_INVALID)
    if sig is JSON_INVALID:
        print(text[:1500])
    else:
        print(f"{len(sig) if isinstance(sig, list) else '?'} signal(s)")
        print(json.dumps(sig, ensure_ascii=False, indent=1)[:1500])

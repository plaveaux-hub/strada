"""
Shared utilities for the pipeline package.
Kept in a separate module to avoid circular imports.
"""



def _clean_json(raw: str) -> str:
    """
    Strip markdown code fences and fix common LLM JSON issues.

    Handles:
      - ```json, ```, ```python fences
      - trailing commas before } or ]
      - // line comments
    """
    import re
    raw = raw.strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw)
        raw = re.sub(r"\s*```\s*$", "", raw)
    # Remove trailing commas before closing bracket/brace
    raw = re.sub(r",\s*([}\]])", r"\1", raw)
    # Remove JS-style line comments
    raw = re.sub(r"//[^\n]*", "", raw)
    return raw.strip()


def extract_json_value(raw: str) -> str | None:
    """
    Locate and return the first complete, bracket-balanced top-level JSON
    value (object or array) found in `raw`, ignoring any prose before or
    after it.

    Small local models (e.g. Ollama phi3) frequently wrap their JSON in
    commentary — "Here is the classification: [...]" or "...] Let me know
    if you need anything else." — which a plain JSON parse chokes on
    even though the actual JSON payload inside is perfectly valid. This
    scans for the first `[` or `{`, then walks forward tracking nesting
    depth and string state (so brackets inside string values don't confuse
    the count) until it returns to depth 0.

    Returns None if no `[`/`{` is found, or if the value never balances
    (i.e. the response was truncated mid-structure — see
    `salvage_truncated_array` for that case).
    """
    start = None
    for i, ch in enumerate(raw):
        if ch in "[{":
            start = i
            break
    if start is None:
        return None

    depth = 0
    in_str = False
    escape = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                return raw[start:i + 1]
    return None  # never balanced — likely truncated


def salvage_truncated_array(raw: str) -> str | None:
    """
    Best-effort recovery for a JSON array truncated mid-element — the most
    common phi3 failure mode when a batch response is cut off by the
    token limit before the closing `]`. Rather than discarding the whole
    batch, this walks the array and keeps every *complete* top-level
    element found before the cut, closing the array there.

    e.g. '[{"a":1},{"a":2},{"a":3' (cut mid-object) -> '[{"a":1},{"a":2}]'

    Returns None if `raw` isn't an array or no complete element was found.
    """
    raw = raw.strip()
    if not raw.startswith("["):
        return None

    depth = 0
    in_str = False
    escape = False
    last_complete_end = None  # index just after the last complete top-level element's closing bracket/quote/etc.
    for i, ch in enumerate(raw):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 1:
                # just closed a top-level element (object) inside the array
                last_complete_end = i + 1

    if last_complete_end is None:
        return None
    salvaged = raw[:last_complete_end].rstrip().rstrip(",") + "]"
    return salvaged

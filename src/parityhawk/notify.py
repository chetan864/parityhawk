"""Optional alert to Slack, Teams or any webhook. OFF unless you give a URL.

Only the verdict and counts are sent: never row values, keys or column data.
"""

import json
import os
import urllib.request

ENV = "PARITYHAWK_WEBHOOK"


def should_send(verdict, when):
    if when == "always":
        return True
    if when == "mismatch":
        return verdict in ("MISMATCH", "ERROR")
    return verdict != "MATCH"  # "problems" (default): EXPLAINED, MISMATCH, ERROR


def message(lines):
    return {"text": "\n".join(l for l in lines if l)}


def for_result(res):
    d = res.get("differences", {})
    return message([
        f"ParityHawk: {res['name']} → {res['verdict']}",
        f"Rows old/new: {res['old'].get('rows', '?'):,} / {res['new'].get('rows', '?'):,}"
        if isinstance(res["old"].get("rows"), int) else "",
        f"Rows with differences: {d.get('rows_different', 0):,} "
        f"(missing {d.get('missing_in_new', 0)}, extra {d.get('extra_in_new', 0)})",
        res.get("verdict_text", ""),
    ])


def send(url, payload, timeout=10):
    """Returns None on success, or an error text. Never raises."""
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
        return None
    except Exception as e:  # network problems must not break the comparison
        return str(e)


def url_from(args_url):
    return args_url or os.environ.get(ENV) or None

"""Export des résultats en CSV ou JSON (sans aucun mot de passe)."""

from __future__ import annotations

import csv
import io
import json

from .engine import TestRun, redact_task

CSV_COLUMNS = [
    "id",
    "proxy",
    "state",
    "method",
    "url",
    "status_code",
    "reason",
    "http_version",
    "elapsed_ms",
    "ttfb_ms",
    "final_url",
    "redirect_count",
    "redirect_chain",
    "body_bytes",
    "content_type",
    "error_type",
    "error_label",
    "error_detail",
    "started_at",
]


def to_json(run: TestRun, tasks: list[dict]) -> str:
    payload = {
        "test": run.info(),
        "summary": run.summary(force=True),
        "results": [redact_task(t) for t in tasks],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


def to_csv(tasks: list[dict]) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for task in tasks:
        row = redact_task(task)
        row["redirect_chain"] = " -> ".join(
            f"{hop['status_code']} {hop['url']}" for hop in task.get("redirects", [])
        )
        writer.writerow(row)
    return "﻿" + buf.getvalue()  # BOM : ouverture correcte dans Excel

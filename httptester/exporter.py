"""Export des résultats en CSV ou JSON (sans aucun mot de passe)."""

from __future__ import annotations

import csv
import io
import json

from .engine import TestRun, redact_task

CSV_COLUMNS = [
    "id",
    "proxy",
    "success",
    "success_reason",
    "failed_step",
    "state",
    "method",
    "url",
    "url2",
    "step1_status_code",
    "step1_elapsed_ms",
    "step1_final_url",
    "step1_error_type",
    "cookies",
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
            f"{hop['status_code']} {hop['url']}" for hop in task.get("redirects") or []
        )
        if row.get("success") is not None:
            row["success"] = "true" if row["success"] else "false"
        steps = task.get("steps") or []
        if steps:
            first = steps[0]
            row["step1_elapsed_ms"] = first["elapsed_ms"]
            row["step1_final_url"] = first["final_url"]
            row["step1_error_type"] = first["error_type"]
        # Noms des cookies de la session uniquement (jamais leurs valeurs)
        row["cookies"] = " ".join(c["name"] for c in task.get("cookies") or [])
        writer.writerow(row)
    return "﻿" + buf.getvalue()  # BOM : ouverture correcte dans Excel

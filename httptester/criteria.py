"""Critère de réussite d'une tâche : statuts HTTP acceptés + valeur JSON attendue (facultative)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_ITEM = re.compile(r"^(?:(?P<cls>[1-5])xx|(?P<lo>\d{3})(?:-(?P<hi>\d{3}))?)$", re.IGNORECASE)
_NO_JSON = object()


class CriterionError(ValueError):
    pass


def parse_status_spec(spec: str) -> list[tuple[int, int]]:
    """« 2xx », « 200,204 », « 200-299 », « 2xx,3xx », « * » -> liste d'intervalles."""
    spec = (spec or "").strip()
    if spec in ("", "*", "any", "tous"):
        return [(100, 599)]
    ranges = []
    for raw in re.split(r"[,\s;]+", spec):
        if not raw:
            continue
        m = _ITEM.match(raw)
        if not m:
            raise CriterionError(
                f"Statut attendu invalide : {raw!r} (exemples : 2xx · 200 · 200-299 · 2xx,302)"
            )
        if m["cls"]:
            c = int(m["cls"]) * 100
            ranges.append((c, c + 99))
        else:
            lo = int(m["lo"])
            hi = int(m["hi"] or lo)
            if hi < lo:
                raise CriterionError(f"Intervalle de statuts invalide : {raw!r}")
            ranges.append((lo, hi))
    return ranges


def parse_expected_json(text: str | None) -> Any:
    """Retourne la valeur JSON attendue, ou _NO_JSON si aucune n'est demandée."""
    if text is None or not str(text).strip():
        return _NO_JSON
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise CriterionError(f"JSON attendu invalide : {exc.msg} (ligne {exc.lineno}, colonne {exc.colno})") from None


def _short(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 80 else text[:77] + "…"


def _strict_equal(actual: Any, expected: Any) -> bool:
    # En Python True == 1 : on distingue booléens et nombres comme en JSON.
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(expected, bool) and isinstance(actual, bool) and actual is expected
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return actual == expected
    if type(actual) is not type(expected):
        return False
    return actual == expected


def json_matches(actual: Any, expected: Any, path: str = "") -> tuple[bool, str]:
    """Correspondance « sous-ensemble » : chaque clé attendue doit exister avec la même valeur.

    Les clés supplémentaires de la réponse sont ignorées ; les listes doivent
    correspondre élément par élément (même longueur).
    """
    where = path or "racine"
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False, f"{where} : objet attendu, reçu {_short(actual)}"
        for key, value in expected.items():
            sub = f"{path}.{key}" if path else str(key)
            if key not in actual:
                return False, f"clé « {sub} » absente de la réponse"
            ok, why = json_matches(actual[key], value, sub)
            if not ok:
                return ok, why
        return True, ""
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            return False, f"« {where} » = {_short(actual)}, attendu {_short(expected)}"
        for i, (a, e) in enumerate(zip(actual, expected)):
            ok, why = json_matches(a, e, f"{path}[{i}]")
            if not ok:
                return ok, why
        return True, ""
    if _strict_equal(actual, expected):
        return True, ""
    return False, f"« {where} » = {_short(actual)}, attendu {_short(expected)}"


@dataclass
class SuccessCriterion:
    status_spec: str = "2xx"
    expected_json_text: str | None = None
    ranges: list[tuple[int, int]] = field(init=False)
    expected_json: Any = field(init=False)

    def __post_init__(self) -> None:
        self.ranges = parse_status_spec(self.status_spec)
        self.expected_json = parse_expected_json(self.expected_json_text)

    @property
    def needs_body(self) -> bool:
        return self.expected_json is not _NO_JSON

    def describe(self) -> str:
        text = f"statut {self.status_spec or '*'}"
        if self.needs_body:
            text += f" et JSON contenant {_short(self.expected_json)}"
        return text

    def evaluate(self, status_code: int, body: bytes | None, body_complete: bool = True) -> tuple[bool, str]:
        if not any(lo <= status_code <= hi for lo, hi in self.ranges):
            return False, f"Statut {status_code} hors critère ({self.status_spec})"
        if not self.needs_body:
            return True, f"Statut {status_code} conforme ({self.status_spec})"
        if not body_complete:
            return False, "Corps trop volumineux pour vérifier le JSON"
        if not body:
            return False, f"Statut {status_code} conforme mais corps vide (JSON attendu)"
        try:
            actual = json.loads(body.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return False, f"Statut {status_code} conforme mais la réponse n'est pas du JSON valide"
        ok, why = json_matches(actual, self.expected_json)
        if ok:
            return True, f"Statut {status_code} et JSON conformes"
        return False, f"JSON non conforme : {why}"

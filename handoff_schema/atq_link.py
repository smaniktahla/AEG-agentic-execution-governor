"""Read-only ATQ linkage for handoff documents (epic E5).

Resolves ``task.atq_id`` → the ATQ task record so a handoff can carry an
authoritative ``title``/``repo``/``kind`` without duplicating ATQ's lifecycle
ownership (design principle P1: *reference, don't duplicate*).

Hard invariants (E5 acceptance / T17):
- **Read-only.** The only network path is HTTP ``GET``. No database path exists
  (this module never imports ``sqlite3``; ``tasks.db`` is touched only by the
  ATQ service itself, never by handoff code). Nothing here ever calls an ATQ
  mutation.
- **Never fabricate.** An unreachable API, a missing task, or a malformed
  record yields ``None`` — callers keep their existing values.
- **Pure enrichment.** ``enrich_handoff`` returns a *new* document and only
  fills fields that are currently empty; it never overwrites non-empty data
  and never mutates its inputs.
- **Escaped URLs.** ``atq_id`` is percent-quoted (``urllib.parse.quote``) into
  the request path, so an id containing ``/`` or ``..`` cannot alter the URL
  structure or escape the ``/tasks/`` prefix (L1).

ATQ record shape (live API, ``GET /tasks/<id>``): ``type`` carries the kind
(``ralf_engineering`` etc.), ``context`` is a JSON string (or object) with
``title``/``repo``, plus ``status``/``assigned_to``/``priority``.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

DEFAULT_ATQ_API_URL = "http://127.0.0.1:8700"

# Fields on task this module may fill, in deterministic order.
ENRICHABLE_FIELDS = ("title", "repo", "kind")


def atq_api_url() -> str:
    """Base URL for the read-only ATQ API (env override: ``ATQ_API_URL``)."""
    return os.environ.get("ATQ_API_URL", DEFAULT_ATQ_API_URL).rstrip("/")


def _parse_context(raw: Any) -> Dict[str, Any]:
    """ATQ ``context`` may arrive as a JSON string or an already-parsed object."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw:
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def normalize_atq_record(record: Any) -> Optional[Dict[str, Any]]:
    """Map a raw ATQ API record onto handoff-relevant fields.

    Returns ``None`` for anything that isn't a dict with a non-empty ``id`` —
    absence is honest, never fabricated.
    """
    if not isinstance(record, dict):
        return None
    atq_id = record.get("id")
    if not isinstance(atq_id, str) or not atq_id:
        return None
    context = _parse_context(record.get("context"))
    title = context.get("title") or record.get("title") or ""
    repo = context.get("repo") or record.get("repo") or ""
    kind = record.get("type") or record.get("kind") or ""
    normalized: Dict[str, Any] = {"atq_id": atq_id}
    if isinstance(title, str) and title:
        normalized["title"] = title
    if isinstance(repo, str) and repo:
        normalized["repo"] = repo
    if isinstance(kind, str) and kind:
        normalized["kind"] = kind
    for key in ("status", "assigned_to", "priority"):
        value = record.get(key)
        if value is not None:
            normalized[key] = value
    return normalized


def fetch_atq_task(
    atq_id: str,
    *,
    base_url: Optional[str] = None,
    timeout: float = 5.0,
    opener=None,
) -> Optional[Dict[str, Any]]:
    """Fetch one ATQ task record, read-only. Returns normalized dict or None.

    ``opener`` is an injection point for tests: a callable mapping
    ``(url, timeout) -> bytes`` (it must only ever perform GETs). Any
    transport failure (unreachable, HTTP error, bad JSON) returns ``None`` —
    the caller falls back to the handoff's own values, never a guess.
    """
    if not atq_id or not isinstance(atq_id, str):
        return None
    # L1: quote the id so path-hostile values ('../', '/', '%') cannot alter
    # the request structure; a valid id passes through unchanged (quote is
    # identity-safe for [A-Za-z0-9._~-]).
    url = f"{base_url or atq_api_url()}/tasks/{urllib.parse.quote(atq_id, safe='')}"
    if opener is None:
        def opener(request_url: str, request_timeout: float) -> bytes:
            request = urllib.request.Request(request_url, method="GET")
            with urllib.request.urlopen(request, timeout=request_timeout) as resp:
                return resp.read()
    try:
        body = opener(url, timeout)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    try:
        record = json.loads(body)
    except (ValueError, TypeError):
        return None
    return normalize_atq_record(record)


def enrich_handoff(
    doc: Dict[str, Any],
    atq_record: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    """Return a new handoff dict with empty ``title``/``repo``/``kind`` filled.

    Pure: the input document is never mutated, non-empty fields are never
    overwritten, and ``atq_record=None`` returns the input unchanged (a copy
    is still returned so callers can rely on a fresh object).
    """
    task = doc.get("task")
    if not isinstance(task, dict) or atq_record is None:
        return dict(doc)
    filled: Dict[str, Any] = {}
    for field in ENRICHABLE_FIELDS:
        current = task.get(field)
        value = atq_record.get(field)
        if (current is None or current == "") and isinstance(value, str) and value:
            filled[field] = value
    if not filled:
        return dict(doc)
    new_task = dict(task)
    new_task.update(filled)
    new_doc = dict(doc)
    new_doc["task"] = new_task
    return new_doc


def enrichable_fields(doc: Dict[str, Any], atq_record: Optional[Dict[str, Any]]) -> List[str]:
    """Which fields *would* be filled — for honest reporting, no mutation."""
    task = doc.get("task")
    if not isinstance(task, dict) or atq_record is None:
        return []
    return [
        field for field in ENRICHABLE_FIELDS
        if (task.get(field) is None or task.get(field) == "")
        and isinstance(atq_record.get(field), str) and atq_record[field]
    ]


def resolve_and_enrich(
    doc: Dict[str, Any],
    *,
    base_url: Optional[str] = None,
    timeout: float = 5.0,
    opener=None,
) -> Dict[str, Any]:
    """Convenience: fetch the doc's ``task.atq_id`` (if any) and enrich.

    Unresolvable or absent ``atq_id`` ⇒ the document is returned unchanged
    (as a copy). Never raises on ATQ connectivity problems.
    """
    task = doc.get("task")
    atq_id = task.get("atq_id") if isinstance(task, dict) else None
    if not atq_id:
        return dict(doc)
    record = fetch_atq_task(atq_id, base_url=base_url, timeout=timeout, opener=opener)
    return enrich_handoff(doc, record)
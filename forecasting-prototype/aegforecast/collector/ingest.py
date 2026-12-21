"""Incremental ingestion — tail-only JSONL scanning with byte cursors.

Author: Ralf (Hermes/Qwen4-35B-A3B)

The historical corpus is parsed at most once per file: cursors record the
byte offset and mtime at the end of the last successful run, and subsequent
runs seek straight to the tail. Truncation/rotation (file shrank below the
cursor) resets that file to full rescan rather than silently skipping.
"""

from __future__ import annotations

import glob
import json
import os
from typing import Callable, Iterator, Optional

from ..adapters.base import AdapterResult
from .store import TelemetryStore


def tail_records(path: str, cursor_offset: int) -> Iterator[tuple[dict, int]]:
    """Yield (parsed_record, byte_offset_after_line) for lines past the cursor.

    Malformed lines are skipped; the cursor still advances past them so a
    bad line is never re-parsed forever.
    """
    size = os.path.getsize(path)
    if size < cursor_offset:
        return  # truncated/rotated: caller resets the cursor
    with open(path, "rb") as stream:
        stream.seek(cursor_offset)
        offset = cursor_offset
        while True:
            line = stream.readline()
            if not line:
                break
            offset += len(line)
            text = line.strip()
            if not text:
                continue
            try:
                yield json.loads(text), offset
            except json.JSONDecodeError:
                continue


class JsonlTailScanner:
    """Scans one JSONL file incrementally using store-backed byte cursors."""

    def __init__(self, store: TelemetryStore):
        self.store = store

    def scan(self, path: str, process: Callable[[dict, AdapterResult], None],
             result: AdapterResult, mtime: Optional[float] = None) -> int:
        """Process only new bytes. `process(record, result)` per record.
        Returns the number of records ingested."""
        cursor = self.store.get_file_cursor(path)
        if cursor and mtime is not None and abs(cursor.mtime - mtime) < 1e-6:
            offset = cursor.offset
        elif cursor:
            offset = 0 if cursor.offset > os.path.getsize(path) else cursor.offset
        else:
            offset = 0
        count = 0
        end = offset
        for record, new_offset in tail_records(path, offset):
            process(record, result)
            end = new_offset
            count += 1
        if count or end != offset:
            self.store.set_file_cursor(path, end,
                                       mtime if mtime is not None
                                       else os.path.getmtime(path))
        return count


def scan_jsonl_root(root: str, store: TelemetryStore,
                    process: Callable[[dict, AdapterResult], None],
                    result: AdapterResult, pattern: str = "**/*.jsonl",
                    max_files: int = 500) -> dict[str, int]:
    """Incrementally scan a tree of JSONL files. Returns per-path counts."""
    counts: dict[str, int] = {}
    scanner = JsonlTailScanner(store)
    paths = sorted(glob.glob(os.path.join(root, pattern), recursive=True))
    for path in paths[-max_files:]:
        counts[path] = scanner.scan(path, process, result)
    return counts
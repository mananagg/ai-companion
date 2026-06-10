"""Tamper-evident audit log for agentic actions (Stage A3).

Every tool call — allowed, confirmed, or denied — gets one append-only JSONL
record with a SHA-256 hash chain (each record commits to the previous one).
verify() walks the chain and reports the first broken link, so after-the-fact
editing of the log is detectable. Blueprint §8.7: "what did it do and why"
must always be answerable.

This is deliberately a flat file, not a table in memory.db: the audit trail
is system evidence, not conversational memory, and a separate file keeps the
concerns (and the threat surface) apart.
"""
import hashlib
import json
import os
import threading
import time
from typing import Dict, List, Optional, Tuple

from .config import expand


def _record_hash(prev_hash: str, payload: str) -> str:
    h = hashlib.sha256()
    h.update(prev_hash.encode())
    h.update(payload.encode())
    return h.hexdigest()


class AuditLog:
    GENESIS = "0" * 64

    def __init__(self, path: str = "~/.ai-companion/audit.log"):
        self.path = expand(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._lock = threading.Lock()
        self._last_hash = self._read_last_hash()

    def _read_last_hash(self) -> str:
        if not os.path.exists(self.path):
            return self.GENESIS
        last = None
        with open(self.path) as f:
            for line in f:
                line = line.strip()
                if line:
                    last = line
        if not last:
            return self.GENESIS
        try:
            return json.loads(last)["hash"]
        except Exception:
            # Corrupt tail — keep appending with a fresh link; verify() will
            # still flag the corruption point.
            return self.GENESIS

    def record(self, tool: str, args: Dict, verdict: str, reason: str,
               result_summary: str = "", confirmed_by_user: Optional[bool] = None) -> None:
        """One audit record per tool-call decision. args are truncated so a
        huge file write doesn't bloat the log; full content is never needed
        to answer 'what did it do'."""
        entry = {
            "ts": time.time(),
            "tool": tool,
            "args": {k: (v[:300] + "…" if isinstance(v, str) and len(v) > 300 else v)
                     for k, v in (args or {}).items()},
            "verdict": verdict,
            "reason": reason,
            "confirmed_by_user": confirmed_by_user,
            "result": result_summary[:300],
        }
        payload = json.dumps(entry, sort_keys=True, ensure_ascii=False)
        with self._lock:
            h = _record_hash(self._last_hash, payload)
            entry["prev_hash"] = self._last_hash
            entry["hash"] = h
            with open(self.path, "a") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            self._last_hash = h

    def verify(self) -> Tuple[bool, str]:
        """Walk the chain. Returns (ok, message). A broken link means a
        record was edited or removed after the fact."""
        if not os.path.exists(self.path):
            return True, "no audit log yet"
        prev = self.GENESIS
        with open(self.path) as f:
            for i, line in enumerate(f, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except Exception:
                    return False, f"line {i}: unparseable record"
                stored_hash = entry.pop("hash", None)
                stored_prev = entry.pop("prev_hash", None)
                if stored_prev != prev:
                    return False, f"line {i}: chain break (prev_hash mismatch)"
                payload = json.dumps(entry, sort_keys=True, ensure_ascii=False)
                if _record_hash(prev, payload) != stored_hash:
                    return False, f"line {i}: record content was modified"
                prev = stored_hash
        return True, "chain intact"

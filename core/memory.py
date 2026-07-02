"""Persistent memory store — SQLite backend.

Stage A2 substep 1: turns table + drop-in compatibility with SimpleMemory.
Substep 2 (this commit): embeddings + vector recall via sentence-transformers
and pure-numpy cosine similarity. Substep 3 adds heuristic fact extraction.
Substep 4 adds affect state + LLM context composition.

DESIGN NOTES
- Append-only writes; rows are never overwritten. Facts can be tombstoned.
- All four tables (turns / facts / affect / embeddings) get their schema NOW
  even though substep 2 only actively writes turns + embeddings. Saves
  migration work as the rest lands.
- We use stdlib sqlite3 (no extension loading needed) + numpy for vector
  search. For our scale (thousands of turns), pure-numpy cosine is fast
  enough (~5 ms search over 10k vectors). Migrating to sqlite-vec or an
  external store is a one-method swap if/when we need it.
- Encryption is deferred to A2.5 (SQLCipher + Keychain key). FileVault gives
  at-rest protection at the OS layer in the meantime — documented gap, not
  a forgotten one. See task_66f1c6e9.

SCHEMA OVERVIEW
- turns        : every spoken exchange. user/assistant role + content + ts.
- facts        : durable structured facts about the user/world. (substep 3)
- affect       : append-only emotional state snapshots. (substep 4)
- embeddings   : BLOB-stored sentence-embedding vectors, joined back to
                 turns via (source_kind, source_id).

prev_hash / hash columns on turns + facts are populated but NOT verified
yet. The verification pass is A2.5 — schema-forward design.
"""
import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import uuid
from typing import Dict, List, Optional

import numpy as np

from .interfaces import Memory
from .config import expand


# Same stage-direction / markdown regex used in dialogue. We filter content
# here too so legacy *silence* / *no response* / *I remain silent* rows that
# leaked into the DB before substep-2b don't get surfaced back into the LLM
# prompt as few-shot examples (the bug that caused the *silence* loop).
_UNSPEAKABLE = re.compile(r"\*[^*\n]*\*+|_[^_\n]+_|`[^`\n]+`")


def _speakable(text: str) -> str:
    """Strip stage directions/markdown and trim. Empty result = nothing was
    actually said and the row shouldn't surface in recall or recent."""
    return _UNSPEAKABLE.sub("", text or "").strip()


# Heuristic fact extraction (substep 3). Only fires on EXPLICIT statements —
# we'd rather capture fewer, correct facts than guess. LLM-driven extraction
# (catches implicit facts, async after each turn) is A2.5.
# Each pattern maps a regex (case-insensitive) to (kind, subject) and the
# captured group 1 is the fact value.
_FACT_PATTERNS = [
    (re.compile(r"\bmy name is (\w[\w '\-]{0,40})", re.I),            "identity", "user.name"),
    (re.compile(r"\bcall me (\w[\w '\-]{0,40})", re.I),              "identity", "user.name"),
    # "I'm a/an X" → role. Checked before the looser likes/work patterns.
    (re.compile(r"\bi'?m (?:a|an) (\w[\w '\-]{0,40})", re.I),         "identity", "user.role"),
    (re.compile(r"\bi am (?:a|an) (\w[\w '\-]{0,40})", re.I),         "identity", "user.role"),
    (re.compile(r"\bi (?:work|working) (?:on|as|at|in) (\w[\w '\-]{0,60})", re.I), "work", "user.work"),
    (re.compile(r"\bi live in (\w[\w '\-]{0,40})", re.I),            "location", "user.location"),
    (re.compile(r"\bi'?m from (\w[\w '\-]{0,40})", re.I),            "location", "user.origin"),
    (re.compile(r"\bmy (?:favorite|favourite) (\w[\w '\-]{0,60})", re.I), "preference", "user.favorite"),
    (re.compile(r"\bi (?:love|really like|enjoy) (\w[\w '\-]{0,60})", re.I), "preference", "user.likes"),
    (re.compile(r"\bi (?:hate|really dislike|can't stand) (\w[\w '\-]{0,60})", re.I), "preference", "user.dislikes"),
    (re.compile(r"\bi have (?:a|an) (\w[\w '\-]{0,60})", re.I),       "possession", "user.has"),
    # The user naming the companion — the Her moment. "I'll call you Nova" /
    # "your name is Nova" / "let's name you Nova".
    (re.compile(r"\b(?:i'?ll call you|your name is|let'?s (?:call|name) you|i name you) (\w[\w'\-]{1,30})", re.I),
     "identity", "companion.name"),
]

# "my name is Bunin. That is spelled as M A N A N." — STT mangles proper
# nouns constantly, but users instinctively spell them out. A run of single
# letters after a spell-cue is the user's ground truth and BEATS whatever the
# recognizer thought it heard.
_SPELLED_NAME = re.compile(
    r"\bspell\w*\s+(?:as\s+|is\s+|out\s+)?"
    r"([A-Za-z](?:[\s\-,.]+[A-Za-z]\b){2,})",
)


def _spelled_name(text: str):
    m = _SPELLED_NAME.search(text)
    if not m:
        return None
    letters = re.findall(r"[A-Za-z]", m.group(1))
    if len(letters) < 3:
        return None
    return "".join(letters).capitalize()


# Words that follow "I'm a / I am a" but are transient/junk, not durable
# roles ("I'm a bit tired", "I am a little confused").
_TRANSIENT_DESCRIPTORS = {
    "bit", "little", "lot", "good", "fine", "okay", "ok", "alright", "great",
    "tired", "sleepy", "happy", "sad", "bored", "busy", "hungry", "sorry",
    "big", "huge", "small", "real", "total", "complete", "bit.",
}


def _extract_facts(text: str):
    """Pull durable facts from a user utterance. Returns list of
    (kind, subject, value). Conservative by design.

    First matching pattern per subject wins (so "I'm a teacher" registers as
    a role, not also as a vaguer descriptor). De-dupes by subject."""
    # Questions aren't statements: "What's my favorite tea?" must not store
    # user.favorite='tea'. (Found by the conversation harness.)
    if text.strip().endswith("?"):
        return []
    found = []
    seen_subjects = set()
    # A spelled-out name is ground truth — it wins over the (likely
    # misheard) name captured by the "my name is X" pattern.
    spelled = _spelled_name(text)
    if spelled and re.search(r"\b(name|call me)\b", text, re.I):
        found.append(("identity", "user.name", spelled))
        seen_subjects.add("user.name")
    for pattern, kind, subject in _FACT_PATTERNS:
        if subject in seen_subjects:
            continue
        m = pattern.search(text)
        if not m:
            continue
        value = m.group(1).strip().rstrip(".,!?")
        # Cut at clause boundaries — "Manan and I have a cat" is not a name.
        value = re.split(r",|;|\.|\s+(?:and|but|who|which|so|because)\s+",
                         value)[0].strip()
        if not value or len(value) < 2:
            continue
        first_word = value.split()[0].lower()
        if subject == "user.role" and first_word in _TRANSIENT_DESCRIPTORS:
            continue
        found.append((kind, subject, value))
        seen_subjects.add(subject)
    return found


_SCHEMA = """
CREATE TABLE IF NOT EXISTS turns (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id  TEXT    NOT NULL,
    ts          REAL    NOT NULL,
    role        TEXT    NOT NULL,        -- user | assistant | system
    content     TEXT    NOT NULL,
    prev_hash   TEXT,                    -- A2.5 will verify
    hash        TEXT
);
CREATE INDEX IF NOT EXISTS idx_turns_session ON turns(session_id);
CREATE INDEX IF NOT EXISTS idx_turns_ts ON turns(ts);

CREATE TABLE IF NOT EXISTS facts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    ts              REAL    NOT NULL,
    last_referenced REAL,
    subject         TEXT    NOT NULL,    -- "user" | "user.mom" | ...
    kind            TEXT    NOT NULL,    -- "identity" | "preference" | ...
    content         TEXT    NOT NULL,
    confidence      REAL    NOT NULL DEFAULT 1.0,
    source_turn_id  INTEGER REFERENCES turns(id),
    tombstone       INTEGER NOT NULL DEFAULT 0,
    prev_hash       TEXT,
    hash            TEXT
);
CREATE INDEX IF NOT EXISTS idx_facts_subject ON facts(subject);

CREATE TABLE IF NOT EXISTS affect (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          REAL    NOT NULL,
    valence     REAL    NOT NULL DEFAULT 0.0,    -- -1..1
    energy      REAL    NOT NULL DEFAULT 0.5,    -- 0..1
    intimacy    REAL    NOT NULL DEFAULT 0.5,    -- 0..1
    warmth      REAL    NOT NULL DEFAULT 0.7,    -- 0..1
    curiosity   REAL    NOT NULL DEFAULT 0.6,    -- 0..1
    playfulness REAL    NOT NULL DEFAULT 0.5,    -- 0..1
    meta_json   TEXT                              -- extensibility
);
CREATE INDEX IF NOT EXISTS idx_affect_ts ON affect(ts);

CREATE TABLE IF NOT EXISTS embeddings (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    source_kind  TEXT    NOT NULL,        -- 'turn' | 'fact'
    source_id    INTEGER NOT NULL,
    embedding    BLOB    NOT NULL,        -- float32 little-endian, shape (dim,)
    UNIQUE(source_kind, source_id)
);
CREATE INDEX IF NOT EXISTS idx_emb_src ON embeddings(source_kind, source_id);
"""


def _row_hash(prev_hash: Optional[str], role: str, content: str, ts: float) -> str:
    """Cheap SHA-256 chain. Lets A2.5 detect any after-the-fact tampering of
    a row by recomputing and walking the chain."""
    h = hashlib.sha256()
    h.update((prev_hash or "").encode())
    h.update(role.encode())
    h.update(content.encode())
    h.update(f"{ts:.6f}".encode())
    return h.hexdigest()


class SQLiteMemory(Memory):
    """Drop-in SQLite replacement for the old JSON SimpleMemory. Behaves
    identically to the dialogue layer right now (history + append). The
    same instance is the foundation that subsequent substeps build vector
    recall, facts, and affect on top of.
    """

    def __init__(self, cfg):
        m = cfg.section("memory", "sqlite")
        self.path = expand(m.get("path", "~/.ai-companion/memory.db"))
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._session_id = str(uuid.uuid4())
        # check_same_thread=False because the dialogue layer's worker threads
        # (synth/play) may not touch memory, but `factory` runs init on main
        # while dialogue may run from other contexts in future. Lock-guard
        # for safety.
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = NORMAL")
        self._db.executescript(_SCHEMA)
        # `hidden`: quarantine flag for poisoned rows (e.g. assistant turns
        # full of fake markdown headlines from old buggy sessions — seeding
        # them back into context teaches the model to fake again). Rows are
        # never deleted (append-only, hash chain stays verifiable); hidden
        # rows just never reach the LLM. ALTER is a no-op when present.
        try:
            self._db.execute(
                "ALTER TABLE turns ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")
        except sqlite3.OperationalError:
            pass  # column already exists
        self._db.commit()
        self._lock = threading.Lock()

        # ---- Vector recall (substep 2) ----
        v = cfg.section("memory", "vector_recall")
        self.vector_recall_enabled = bool(v.get("enabled", True))
        self.embed_model_name = v.get("model", "all-MiniLM-L6-v2")
        self.embed_dim = int(v.get("dim", 384))
        self.recall_k = int(v.get("k", 5))
        self.recent_n = int(v.get("recent_n", 10))
        # Floor on similarity for relevant_turns. Below this we'd be surfacing
        # noise — e.g. "Who are you?" matching against "what coffee do I
        # like." Cosine sim is in [-1, 1]; 0.30 is the empirical sweet spot
        # for all-MiniLM. Lower = more recall, more noise; higher = less.
        self.recall_min_similarity = float(v.get("min_similarity", 0.30))
        self._embedder = None
        # In-memory index: parallel arrays kept in sync with the embeddings
        # table. Cosine sim is the dot product because we normalise on encode.
        self._index_vecs: np.ndarray = np.zeros((0, self.embed_dim), dtype=np.float32)
        self._index_ids: List[int] = []
        self._index_lock = threading.Lock()

        # ---- Fact extraction (substep 3) ----
        f = cfg.section("memory", "facts")
        self.fact_extraction_enabled = bool(f.get("enabled", True))

        # One-shot migration from the legacy JSON store, if present and DB
        # is empty. Honest path: dump the JSON into the turns table tagged
        # with a single 'imported' session_id so it doesn't pollute recent.
        self._migrate_json_if_needed(cfg)

        # Embedder load is expensive (~5s); only pay it if enabled.
        if self.vector_recall_enabled:
            self._init_vector_index()

    # ---- Memory interface (current ABC: history / append) ----
    def history(self) -> List[Dict[str, str]]:
        """All turns, in chronological order. Matches SimpleMemory shape so
        the dialogue layer doesn't change.

        Substep 2 will introduce recent_turns(n) + relevant_turns(query) and
        the dialogue will compose richer context — but the dumb 'all turns'
        path stays as the fallback / for compatibility."""
        with self._lock:
            cur = self._db.execute(
                "SELECT role, content FROM turns ORDER BY id ASC"
            )
            return [{"role": r, "content": c} for r, c in cur.fetchall()]

    def append(self, role: str, content: str) -> None:
        """Record one turn + embed it. Computes the hash chain link forward
        from the last row's hash so A2.5 can verify the chain. Writes commit
        immediately — we never want to lose a turn to a crash."""
        ts = time.time()
        with self._lock:
            prev_hash_row = self._db.execute(
                "SELECT hash FROM turns ORDER BY id DESC LIMIT 1"
            ).fetchone()
            prev_hash = prev_hash_row[0] if prev_hash_row else None
            h = _row_hash(prev_hash, role, content, ts)
            cur = self._db.execute(
                "INSERT INTO turns (session_id, ts, role, content, prev_hash, hash) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (self._session_id, ts, role, content, prev_hash, h),
            )
            turn_id = cur.lastrowid
            self._db.commit()

        # Embed + index. Skip too-short content (greetings, "Hmm.") that
        # would add noise to vector recall without semantic value.
        if (self.vector_recall_enabled and self._embedder is not None
                and len(content.strip()) >= 4):
            self._embed_and_store("turn", turn_id, content)

        # Heuristic fact extraction on USER turns only (substep 3).
        if self.fact_extraction_enabled and role == "user":
            for kind, subject, value in _extract_facts(content):
                # Identity guard: STT mishears names constantly ("Manan" →
                # "Mike"), and one bad transcription must not overwrite an
                # established identity. A DIFFERENT name is only accepted
                # with strong evidence: spelled out letter-by-letter, or an
                # explicit "call me X".
                if subject == "user.name":
                    current = next((f["content"] for f in self.facts_about("user")
                                    if f["subject"] == "user.name"), None)
                    strong = (_spelled_name(content) is not None
                              or re.search(r"\bcall me\b", content, re.I))
                    if (current and value.lower() != current.lower()
                            and not strong):
                        print(f"[ memory: ignoring name change "
                              f"'{current}'→'{value}' (weak evidence — say "
                              f"'call me {value}' or spell it to change) ]")
                        continue
                self.remember_fact(subject, value, kind=kind, source_turn_id=turn_id)

    # ---- Affect (A4.5) ----
    _AFFECT_DIMS = ("valence", "energy", "intimacy", "warmth",
                    "curiosity", "playfulness")

    def get_affect(self) -> Optional[Dict[str, float]]:
        """Latest affect snapshot as {dim: value, 'ts': ts}, or None if none
        recorded yet (caller then uses baselines)."""
        cols = ", ".join(self._AFFECT_DIMS)
        with self._lock:
            row = self._db.execute(
                f"SELECT ts, {cols} FROM affect ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return None
        d = {"ts": row[0]}
        for i, dim in enumerate(self._AFFECT_DIMS):
            d[dim] = row[i + 1]
        return d

    def save_affect(self, state: Dict[str, float]) -> None:
        """Append a new affect snapshot (append-only history)."""
        ts = time.time()
        cols = ", ".join(self._AFFECT_DIMS)
        ph = ", ".join("?" * len(self._AFFECT_DIMS))
        vals = [float(state.get(d, 0.5)) for d in self._AFFECT_DIMS]
        with self._lock:
            self._db.execute(
                f"INSERT INTO affect (ts, {cols}) VALUES (?, {ph})",
                [ts] + vals)
            self._db.commit()

    # ---- Facts (substep 3) ----
    def remember_fact(self, subject: str, content: str, kind: str = "general",
                      confidence: float = 1.0, source_turn_id: Optional[int] = None):
        """Store a durable fact. If a non-tombstoned fact already exists for
        this (subject, kind) we tombstone the old one first — facts update
        rather than accumulate duplicates (latest "my favorite X" wins).
        Append-only: we never edit in place, we tombstone + insert."""
        ts = time.time()
        with self._lock:
            # Skip exact duplicates (same subject+content already live).
            dup = self._db.execute(
                "SELECT id FROM facts WHERE subject=? AND content=? AND tombstone=0",
                (subject, content),
            ).fetchone()
            if dup:
                self._db.execute("UPDATE facts SET last_referenced=? WHERE id=?", (ts, dup[0]))
                self._db.commit()
                return
            # Supersede older fact of the same (subject, kind).
            self._db.execute(
                "UPDATE facts SET tombstone=1 WHERE subject=? AND kind=? AND tombstone=0",
                (subject, kind),
            )
            prev_hash_row = self._db.execute(
                "SELECT hash FROM facts ORDER BY id DESC LIMIT 1"
            ).fetchone()
            prev_hash = prev_hash_row[0] if prev_hash_row else None
            h = _row_hash(prev_hash, subject, content, ts)
            self._db.execute(
                "INSERT INTO facts (ts, last_referenced, subject, kind, content, "
                "confidence, source_turn_id, tombstone, prev_hash, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (ts, ts, subject, kind, content, confidence, source_turn_id, prev_hash, h),
            )
            self._db.commit()
        print(f"[ memory: learned {subject} = {content!r} ]")

    def facts_about(self, subject_prefix: str = "user") -> List[Dict[str, str]]:
        """All live facts whose subject starts with the prefix (default all
        user facts). Most-recently-referenced first."""
        with self._lock:
            rows = self._db.execute(
                "SELECT subject, kind, content, confidence FROM facts "
                "WHERE subject LIKE ? AND tombstone=0 "
                "ORDER BY last_referenced DESC",
                (subject_prefix + "%",),
            ).fetchall()
        return [
            {"subject": r[0], "kind": r[1], "content": r[2], "confidence": r[3]}
            for r in rows
        ]

    # ---- Substep-2 reads ----
    def recent_turns(self, n: Optional[int] = None) -> List[Dict[str, str]]:
        """Recent turns, filtered to skip rows whose stripped content is
        empty. Without this filter, legacy `*silence*` / `*no response*`
        assistant rows would land back in the LLM prompt as few-shot
        examples — exactly the loop that produced 50 lines of *silence*."""
        n = n if n is not None else self.recent_n
        # Over-fetch then filter — sqlite-side LIKE-filtering for asterisks
        # is awkward and the filter is cheap.
        with self._lock:
            rows = self._db.execute(
                "SELECT role, content FROM turns WHERE hidden=0 "
                "ORDER BY id DESC LIMIT ?",
                (n * 3,),
            ).fetchall()
        out = []
        for role, content in rows:
            speakable = _speakable(content)
            if not speakable:
                continue
            # Defense in depth: assistant turns carrying markdown-link debris
            # ("[Headline 1](Link 1)") are few-shot poison — never resurface
            # them even if they weren't flagged hidden yet.
            if role == "assistant" and "](" in speakable:
                continue
            # Substitute the cleaned content; legacy rows with raw asterisks
            # never reach the prompt that way.
            out.append({"role": role, "content": speakable})
            if len(out) >= n:
                break
        return list(reversed(out))

    def relevant_turns(self, query: str, k: Optional[int] = None) -> List[Dict[str, str]]:
        """Top-K USER turns semantically nearest the query. Empty list when
        vector recall is disabled or the index is empty.

        Deliberately returns ONLY user turns: recall is meant to surface what
        the user told you, not echo the AI's own past lines back at it. Feeding
        the assistant its own prior turns reinforced the parrot loop (it kept
        re-asking 'how's the tractor model project?'). Over-fetch candidates
        then filter to user role so we still get ~k results."""
        k = k if k is not None else self.recall_k
        if (not self.vector_recall_enabled or self._embedder is None
                or len(query.strip()) < 4):
            return []
        # Over-fetch: we filter to user-role afterward, so pull a wider pool.
        pool = max(k * 5, 20)
        with self._index_lock:
            if len(self._index_ids) == 0:
                return []
            qvec = self._embedder.encode([query], normalize_embeddings=True)[0]
            qvec = np.nan_to_num(qvec.astype(np.float32))
            # Cosine sim == dot product (we normalised both). Higher = closer.
            # Inputs are pre-validated finite (see _rebuild_index); macOS
            # Accelerate BLAS still raises spurious FPE flags in sgemm, so we
            # silence errstate for the matmul and belt with nan_to_num.
            with np.errstate(all="ignore"):
                sims = np.nan_to_num(self._index_vecs @ qvec,
                                     nan=-1.0, posinf=-1.0, neginf=-1.0)
            if len(sims) <= pool:
                order = np.argsort(-sims)
            else:
                top = np.argpartition(sims, -pool)[-pool:]
                order = top[np.argsort(-sims[top])]
            picked_ids = [self._index_ids[i] for i in order]
            picked_sims = [float(sims[i]) for i in order]

        # Pull the actual turn content. Single query with the id list.
        with self._lock:
            placeholders = ",".join("?" * len(picked_ids))
            rows = self._db.execute(
                f"SELECT id, role, content FROM turns "
                f"WHERE hidden=0 AND id IN ({placeholders})",
                picked_ids,
            ).fetchall()
        by_id = {r[0]: (r[1], r[2]) for r in rows}
        out = []
        for tid, sim in zip(picked_ids, picked_sims):
            if tid not in by_id:
                continue
            # Threshold below which we'd surface noise instead of signal.
            if sim < self.recall_min_similarity:
                continue
            role, content = by_id[tid]
            if role != "user":          # recall = what THEY said, not our echo
                continue
            speakable = _speakable(content)
            # Skip legacy garbage rows (*silence*-only) and very-short noise.
            if not speakable or len(speakable) < 4:
                continue
            out.append({
                "id": tid, "role": role, "content": speakable,
                "similarity": sim,
            })
            if len(out) >= k:
                break
        return out

    # ---- Internals ----
    def _init_vector_index(self):
        """Load the embedder, backfill any turns lacking embeddings, build
        the in-memory index for fast similarity search."""
        from sentence_transformers import SentenceTransformer
        t0 = time.time()
        print(f"[ memory: loading embedder '{self.embed_model_name}'... ]")
        self._embedder = SentenceTransformer(self.embed_model_name)
        print(f"[ memory: embedder ready ({time.time()-t0:.1f}s) ]")

        # Backfill: any turn without an embedding row. Batched encode for speed.
        with self._lock:
            missing = self._db.execute("""
                SELECT t.id, t.content FROM turns t
                LEFT JOIN embeddings e
                    ON e.source_kind = 'turn' AND e.source_id = t.id
                WHERE e.id IS NULL AND length(trim(t.content)) >= 4
                ORDER BY t.id ASC
            """).fetchall()
        if missing:
            print(f"[ memory: embedding {len(missing)} backfilled turns... ]")
            BATCH = 32
            for start in range(0, len(missing), BATCH):
                chunk = missing[start:start + BATCH]
                vecs = self._embedder.encode(
                    [c for _, c in chunk],
                    normalize_embeddings=True,
                ).astype(np.float32)
                with self._lock:
                    self._db.executemany(
                        "INSERT INTO embeddings(source_kind, source_id, embedding) VALUES ('turn', ?, ?)",
                        [(tid, v.tobytes()) for (tid, _), v in zip(chunk, vecs)],
                    )
                    self._db.commit()
            print(f"[ memory: backfill done ]")

        # Load all embeddings into the in-memory index.
        self._rebuild_index()

    def _rebuild_index(self):
        """Pull every embedding row into a single (N, dim) float32 array
        plus a parallel id list — VALIDATING each row. Corrupt rows (wrong
        byte length, NaN/Inf values — these caused divide-by-zero/overflow
        warnings in the similarity matmul and garbage recall) are dropped
        from the index AND deleted from the table so the next boot's
        backfill regenerates them cleanly. Self-healing."""
        with self._lock:
            rows = self._db.execute(
                "SELECT source_id, embedding FROM embeddings "
                "WHERE source_kind='turn' ORDER BY id ASC"
            ).fetchall()
        ids, vec_list, bad_ids = [], [], []
        want_bytes = self.embed_dim * 4          # float32
        for sid, blob in rows:
            if not blob or len(blob) != want_bytes:
                bad_ids.append(sid)
                continue
            v = np.frombuffer(blob, dtype=np.float32)
            if not np.all(np.isfinite(v)) or float(np.abs(v).max()) > 1e3:
                bad_ids.append(sid)
                continue
            ids.append(sid)
            vec_list.append(v)
        if bad_ids:
            print(f"[ memory: dropped {len(bad_ids)} corrupt embeddings — "
                  "they'll regenerate on next boot ]")
            with self._lock:
                ph = ",".join("?" * len(bad_ids))
                self._db.execute(
                    f"DELETE FROM embeddings WHERE source_kind='turn' "
                    f"AND source_id IN ({ph})", bad_ids)
                self._db.commit()
        with self._index_lock:
            if vec_list:
                self._index_vecs = np.stack(vec_list).astype(np.float32)
            else:
                self._index_vecs = np.zeros((0, self.embed_dim), dtype=np.float32)
            self._index_ids = ids

    def _embed_and_store(self, source_kind: str, source_id: int, text: str):
        """Encode + write to DB + append to in-memory index. Sync path —
        ~30 ms on M4 for a single sentence, comfortably under the 700 ms
        endpointing window that gates the next user turn."""
        vec = self._embedder.encode([text], normalize_embeddings=True)[0].astype(np.float32)
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO embeddings(source_kind, source_id, embedding) "
                "VALUES (?, ?, ?)",
                (source_kind, source_id, vec.tobytes()),
            )
            self._db.commit()
        if source_kind == "turn":
            with self._index_lock:
                self._index_vecs = np.vstack([self._index_vecs, vec[None, :]])
                self._index_ids.append(source_id)

    # ---- migration helpers ----
    def _migrate_json_if_needed(self, cfg):
        """If a legacy memory.json exists and the SQLite DB has no turns
        yet, import the JSON. Tagged as a single 'legacy-import' session so
        substep 2's recency queries don't surface ancient stuff as 'recent'.
        """
        with self._lock:
            count = self._db.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        if count > 0:
            return
        # Find the legacy file the old SimpleMemory wrote to.
        legacy_path = expand(
            cfg.get("memory", "simple", "path",
                    default="~/.ai-companion/memory.json")
        )
        if not os.path.exists(legacy_path):
            return
        try:
            with open(legacy_path) as f:
                msgs = json.load(f)
        except Exception:
            return
        if not isinstance(msgs, list) or not msgs:
            return
        legacy_session = "legacy-import"
        # Walk and insert; build the hash chain as we go.
        ts0 = time.time() - len(msgs)  # synthetic monotonic timestamps
        prev_hash = None
        with self._lock:
            for i, m in enumerate(msgs):
                role = m.get("role", "user")
                content = m.get("content", "")
                ts = ts0 + i
                h = _row_hash(prev_hash, role, content, ts)
                self._db.execute(
                    "INSERT INTO turns (session_id, ts, role, content, prev_hash, hash) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (legacy_session, ts, role, content, prev_hash, h),
                )
                prev_hash = h
            self._db.commit()
        print(f"[ memory: imported {len(msgs)} legacy turns from {legacy_path} ]")

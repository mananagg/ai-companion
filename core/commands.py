"""Deterministic command layer — the zero-token path.

Most of what a companion is asked to do all day is unambiguous: open an app,
play music, set the volume, save a note, start a timer. Sending those through
a language model buys nothing and costs everything — tokens on every turn, and
(on a small local model) a confident lie when it "opens Spotify" without
calling anything.

So: match the utterance against declarative intents, run the real tool, and
speak a templated line built from the tool's ACTUAL result. No model in the
loop, no tokens, and no way to claim success that didn't happen.

Anything that doesn't match cleanly falls through to the LLM untouched. This
layer only ever handles the obvious cases — that's the whole point.

Intents are DATA (`commands.yaml`), not code: adding a command is adding a
few lines of YAML, and the engine never learns what "play music" means.

The security cage still applies — every execution goes through
`agent.execute`, so deny zones, confirm gates, and the audit log are
unchanged. A CONFIRM-tier tool asks here exactly as it would there.
"""
import re
from typing import List, Optional

_SLOT = re.compile(r"\{(\w+)\}")


# Real speech is not a command line. "So can you play some music on Spotify
# for me?" is the same request as "play music on spotify", but anchored
# patterns miss it entirely — and a miss means the turn falls through to the
# model, which is exactly the expensive, unreliable path we are avoiding.
# Strip the conversational packaging once, here, so every intent stays a
# simple readable pattern instead of growing its own filler handling.
_LEAD = re.compile(
    r"^(?:\s*(?:so|and|ok|okay|alright|right|well|um+|uh+|hmm+|yeah|yes|"
    r"hey|hi|hello|please|actually|just|now|myra|no|nope|nah|"
    r"let's|lets|let us|come on)\b[\s,]*)+",
    re.IGNORECASE)
_TRAIL = re.compile(
    r"(?:[\s,]*\b(?:please|for me|for us|thanks|thank you|would you|"
    r"could you|will you|ok|okay|alright|now|then|too|as well|"
    r"a bit|a little|a lot|a tad|a touch|slightly)\b)+"
    r"[\s,.!?]*$", re.IGNORECASE)


def _strip_conversational(text: str) -> str:
    """Peel filler off both ends without touching the middle."""
    s = (text or "").strip()
    prev = None
    while s and s != prev:            # fillers stack: "so, ok, hey myra ..."
        prev = s
        s = _LEAD.sub("", s)
        s = _TRAIL.sub("", s)
    return s.strip(" ,.!?") or (text or "").strip()


# People don't speak one clause per turn. "Yeah, let's do that. Could you play
# some music for me?" and "open spotify and play some songs" both carry a real
# command that anchored patterns can never see, because the command is only
# PART of the utterance. Split into clauses and try each — which also makes
# compound requests work: both halves run, in order.
_CLAUSE_SPLIT = re.compile(r"(?<=[.?!])\s+|\s*\b(?:and then|then|and)\b\s*",
                           re.IGNORECASE)


def _candidates(text: str):
    """The whole utterance first, then each clause. Order matters: a single
    command should match as one thing before we consider it as parts."""
    whole = _strip_conversational(text)
    out, seen = [], set()
    for cand in [whole] + _CLAUSE_SPLIT.split(whole):
        c = _strip_conversational(cand)
        if c and c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
    return out


class Intent:
    """One declarative command: patterns → a tool call → a spoken line."""

    def __init__(self, spec: dict):
        self.name = spec.get("name", "?")
        self.tool = spec.get("tool")
        self.args_template = spec.get("args") or {}
        self.say = spec.get("say") or "{result}"
        # `say_result` echoes the tool's own words instead of a template —
        # for tools whose output is the answer (a reading, a lookup).
        self.say_result = bool(spec.get("say_result", False))
        self.patterns = [re.compile(p, re.IGNORECASE)
                         for p in (spec.get("patterns") or [])]

    def match(self, text: str) -> Optional[dict]:
        for pat in self.patterns:
            m = pat.search(_strip_conversational(text))
            if m:
                return {k: (v or "").strip()
                        for k, v in (m.groupdict() or {}).items()}
        return None

    def build_args(self, slots: dict) -> dict:
        """Fill the arg template from the captured slots. A template value of
        '{x}' alone keeps its type; embedded slots render as text."""
        out = {}
        for key, val in self.args_template.items():
            if isinstance(val, str):
                whole = _SLOT.fullmatch(val)
                if whole:
                    got = slots.get(whole.group(1), "")
                    if got == "":
                        continue          # optional slot didn't match — omit
                    # Regex captures are always strings; a tool expecting a
                    # number then blows up on the first comparison. Coerce
                    # here so intents stay declarative and tools stay typed.
                    out[key] = int(got) if re.fullmatch(r"-?\d+", got) else got
                else:
                    out[key] = _SLOT.sub(
                        lambda m: slots.get(m.group(1), ""), val).strip()
            else:
                out[key] = val
        return out


class CommandRouter:
    """Tries every intent in order; first clean match wins."""

    def __init__(self, agent, cfg):
        c = cfg.section("commands")
        self.enabled = bool(c.get("enabled", True))
        self.explain = bool(c.get("explain", True))
        self.agent = agent
        self.intents: List[Intent] = [Intent(s) for s in (c.get("intents") or [])]

    def __len__(self):
        return len(self.intents)

    def handle(self, text: str) -> Optional[str]:
        """Return the spoken reply if this turn was handled with no model at
        all, else None to let the LLM take it."""
        if not (self.enabled and self.agent and text and text.strip()):
            return None
        spoken, ran = [], set()
        for cand in _candidates(text):
            for intent in self.intents:
                slots = intent.match(cand)
                if slots is None:
                    continue
                if self.agent.registry.get(intent.tool) is None:
                    continue          # tool disabled in config — not our call
                args = intent.build_args(slots)
                key = (intent.tool, tuple(sorted(args.items())))
                if key in ran:
                    break             # same action already done this turn
                result = self.agent.execute(intent.tool, args)
                # Never dress up a failure. If the tool errored or was
                # blocked, hand the whole turn back so she can explain it in
                # her own voice rather than reporting a half-success.
                low = (result or "").lower()
                if low.startswith(("error", "blocked", "denied")) or not result:
                    if self.explain:
                        print(f"[ command '{intent.name}' failed → LLM: "
                              f"{(result or '')[:70]} ]")
                    return None
                ran.add(key)
                if self.explain:
                    print(f"[ command: {intent.name} → {intent.tool} "
                          "(no model, no tokens) ]")
                if intent.say_result:
                    spoken.append(result.strip())
                else:
                    slots["result"] = result.strip()
                    spoken.append(_SLOT.sub(
                        lambda m: slots.get(m.group(1), ""),
                        intent.say).strip())
                break                 # one intent per clause
            if spoken and cand == _candidates(text)[0]:
                break                 # whole utterance matched — don't re-split
        return " ".join(s for s in spoken if s) or None

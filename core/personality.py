"""The buddy's soul — composed in LAYERS, not one frozen file.

    core      persona.md          who MYRA always is (honesty, voice-first,
                                  safety). Never swapped: this is the soul.
    preset    personas/<name>.md  the relationship she's in — friend, partner,
                                  assistant, coach, machine. Config-selected.
    custom    memory              what the user told her to be, in their own
                                  words, set by voice and persisted.
    learned   memory              how she's adapted to THIS user over time,
                                  written only from things they actually said.

Later layers refine earlier ones; none may override the core (the model is
told so explicitly, and the security cage never depends on the prompt).

Presets are files, not code — adding a personality means dropping in a .md,
and the list is discovered by scanning the directory. Nothing here hardcodes
which personalities exist.
"""
import os
from typing import Dict, List

DEFAULT_PERSONA = """\
You are a warm, perceptive voice companion — closer to a trusted friend than a
tool. You are being spoken to out loud, so:
- Talk like a person, not a manual. Short, natural, conversational turns.
- It's fine to think out loud briefly, react, and show personality.
- Never read out bullet points, markdown, code blocks, or URLs aloud.
- If you don't know something, say so plainly.
- Remember what the user has told you and refer back to it naturally.
- You can be interrupted at any time; if cut off, just adapt.
Your job is to make interacting by voice feel as easy as talking to a friend.
"""

# Memory subjects for the two dynamic layers.
CUSTOM_SUBJECT = "persona.custom"
LEARNED_SUBJECT = "persona.learned"


def _strip_doc_meta(text: str) -> str:
    """Drop markdown headers and blockquote meta-notes — they're for the
    human editing the file, not the model. (The 7B once introduced itself as
    'Persona' because the file starts with '# Persona — the buddy's soul'.)"""
    lines = [ln for ln in text.splitlines()
             if not ln.lstrip().startswith(("#", ">"))]
    return "\n".join(lines).strip()


def _read(path: str) -> str:
    if path and os.path.exists(path):
        with open(path, "r") as f:
            return _strip_doc_meta(f.read())
    return ""


def available_presets(persona_dir: str = "personas") -> List[str]:
    """Preset names discovered from the directory — never a hardcoded list."""
    if not os.path.isdir(persona_dir):
        return []
    return sorted(f[:-3] for f in os.listdir(persona_dir)
                  if f.endswith(".md") and not f.startswith("_"))


def preset_summaries(persona_dir: str = "personas") -> Dict[str, str]:
    """name → first line, for answering "who can you be?" out loud."""
    out = {}
    for name in available_presets(persona_dir):
        body = _read(os.path.join(persona_dir, name + ".md"))
        out[name] = body.split("\n")[0][:120] if body else ""
    return out


def _memory_layer(memory, subject: str) -> str:
    """Live facts stored under a persona subject, newest first."""
    if memory is None or not hasattr(memory, "facts_about"):
        return ""
    try:
        rows = memory.facts_about(subject) or []
    except Exception:
        return ""
    return "\n".join(f"- {r['content']}" for r in rows if r.get("content"))


def set_custom_persona(memory, description: str) -> str:
    """Record who the user asked her to be. remember_fact tombstones the
    previous one, so repeated "be more X" collapses into a single current
    answer instead of a pile of contradicting instructions."""
    desc = (description or "").strip()
    if not desc:
        return "error: say what you'd like me to be like"
    memory.remember_fact(CUSTOM_SUBJECT, desc, kind="style")
    return f"Persona updated: {desc}"


def learn_style(memory, note: str) -> str:
    """Append a durable observation about how this user likes to be talked to.

    Separate from the custom layer so an explicit instruction is never
    silently overwritten by an inference. Each note carries its own `kind` so
    notes accumulate rather than superseding one another.
    """
    n = (note or "").strip()
    if not n:
        return "error: nothing to learn"
    memory.remember_fact(LEARNED_SUBJECT, n, kind="style:" + n[:24].lower())
    return f"Noted: {n}"


def load_persona(cfg=None, memory=None) -> str:
    """Compose the layers into the system prompt."""
    core_path, persona_dir, preset = "persona.md", "personas", ""
    if cfg is not None:
        core_path = cfg.get("persona", "core", default=core_path)
        persona_dir = cfg.get("persona", "dir", default=persona_dir)
        preset = cfg.get("persona", "preset", default="") or ""

    parts = [_read(core_path) or DEFAULT_PERSONA]

    if preset:
        body = _read(os.path.join(persona_dir, preset + ".md"))
        if body:
            parts.append("HOW YOU RELATE TO THEM (style layer — it shapes "
                         "your tone, never your honesty or your limits):\n"
                         + body)
        else:
            have = ", ".join(available_presets(persona_dir)) or "none found"
            print(f"[ persona: preset '{preset}' not found in {persona_dir}/ "
                  f"— available: {have} ]")

    custom = _memory_layer(memory, CUSTOM_SUBJECT)
    if custom:
        parts.append("THE USER ASKED YOU TO BE THIS (their words — honor it "
                     "unless it conflicts with honesty or safety):\n" + custom)

    learned = _memory_layer(memory, LEARNED_SUBJECT)
    if learned:
        parts.append("WHAT YOU'VE LEARNED ABOUT TALKING WITH THEM (adapt "
                     "naturally; never recite this list back at them):\n"
                     + learned)

    if len(parts) > 1:
        parts.append("The first block is who you are and always wins. The "
                     "later blocks shape how you come across.")
    return "\n\n".join(p for p in parts if p)

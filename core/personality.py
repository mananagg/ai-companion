"""The buddy's soul. Principle-driven, NOT canned responses. Edit persona.md
to shape who it is — tone, warmth, continuity, boundaries. This is the
product's personality and deserves as much care as the code.

Falls back to a built-in default if persona.md is absent."""
import os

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


def _strip_doc_meta(text: str) -> str:
    """Drop markdown headers and blockquote meta-notes — they're for the
    human editing the file, not the model. (The 7B once introduced itself as
    'Persona' because the file starts with '# Persona — the buddy's soul'.)"""
    lines = [ln for ln in text.splitlines()
             if not ln.lstrip().startswith(("#", ">"))]
    return "\n".join(lines).strip()


def load_persona(path: str = "persona.md") -> str:
    if os.path.exists(path):
        with open(path, "r") as f:
            text = _strip_doc_meta(f.read())
            if text:
                return text
    return DEFAULT_PERSONA

"""Agent loop — connects LLM tool calls to gated execution (Stage A3).

Flow per call:
  LLM emits <tool_call>{json}</tool_call>  →  parse here
  →  SecurityPolicy.classify()             →  DENY / CONFIRM / ALLOW
  →  CONFIRM: ask the user out loud, proceed only on an explicit yes
  →  execute the tool
  →  AuditLog.record() every decision, including denials
  →  result goes back to the LLM as a 'tool' message

The model is never trusted to self-restrain: the verdict comes from code.
A DENY is also reported back to the model in plain words so it can tell the
user honestly what it couldn't do (instead of hallucinating success).
"""
import json
import re
from typing import Callable, Dict, List, Optional

from .audit import AuditLog
from .security import Risk, SecurityPolicy
from .tools import ToolRegistry

# Qwen2.5 emits tool calls as <tool_call>\n{"name": ..., "arguments": {...}}\n</tool_call>
# In practice the model sometimes leaks junk inside the block (e.g. a stray
# <|im_start|> special token before the JSON), so we extract the outermost
# {...} span from each block instead of pattern-matching the JSON directly.
TOOL_BLOCK_RE = re.compile(r"<tool_call>(.*?)(?:</tool_call>|$)", re.DOTALL)


def _json_from_block(inner: str) -> Optional[Dict]:
    start = inner.find("{")
    end = inner.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        return json.loads(inner[start:end + 1])
    except Exception:
        return None


# Fallback: the 4-bit model sometimes drops the <tool_call> wrapper and emits
# a bare {"name": ..., "arguments": {...}} object (occasionally after a leaked
# special token). Strict shape required so ordinary JSON in prose can't be
# misread as a call.
BARE_CALL_RE = re.compile(
    r'\{\s*"name"\s*:\s*"[\w\-.]+"\s*,\s*"arguments"\s*:\s*\{.*?\}\s*\}',
    re.DOTALL)


def parse_tool_calls(text: str) -> List[Dict]:
    """Extract tool calls from a model reply. Malformed JSON is skipped —
    the model just gets no result and can retry."""
    calls = []
    spans = []
    for m in TOOL_BLOCK_RE.finditer(text or ""):
        spans.append(m.span())
        obj = _json_from_block(m.group(1))
        if not obj:
            continue
        name = obj.get("name")
        args = obj.get("arguments") or {}
        if isinstance(args, str):
            # Some templates double-encode arguments.
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        if name:
            calls.append({"name": name, "arguments": args})
    # Bare-JSON fallback, skipping regions already inside <tool_call> blocks.
    for m in BARE_CALL_RE.finditer(text or ""):
        if any(s <= m.start() < e for s, e in spans):
            continue
        try:
            obj = json.loads(m.group(0))
        except Exception:
            continue
        if set(obj.keys()) == {"name", "arguments"} and isinstance(obj["arguments"], dict):
            calls.append({"name": obj["name"], "arguments": obj["arguments"]})
    return calls


class AgentLoop:
    def __init__(self, registry: ToolRegistry, policy: SecurityPolicy,
                 audit: AuditLog,
                 confirm: Optional[Callable[[str], bool]] = None,
                 max_rounds: int = 4):
        self.registry = registry
        self.policy = policy
        self.audit = audit
        # confirm(prompt) -> bool. Wired to a spoken yes/no by the dialogue
        # layer. If absent, CONFIRM verdicts are treated as denied — fail
        # closed, never open.
        self.confirm = confirm
        self.max_rounds = max_rounds

    def llm_schemas(self) -> List[Dict]:
        return self.registry.llm_schemas()

    def execute(self, name: str, args: Dict) -> str:
        """Run one gated tool call; returns the result string for the LLM."""
        tool = self.registry.get(name)
        if tool is None:
            self.audit.record(name, args, "deny", "unknown tool")
            return f"error: no tool named '{name}'"

        verdict = self.policy.classify(tool.spec, args)

        if verdict.risk == Risk.DENY:
            self.audit.record(name, args, "deny", verdict.reason)
            return (f"BLOCKED by security policy: {verdict.reason}. "
                    "This area is off-limits (private/sensitive data). "
                    "Tell the user plainly you can't access it.")

        confirmed = None
        if verdict.risk == Risk.CONFIRM:
            if self.confirm is None:
                self.audit.record(name, args, "deny",
                                  "confirmation required but no confirm channel")
                return ("BLOCKED: this action needs the user's spoken "
                        "confirmation and none is available right now.")
            summary = self._describe(name, args)
            confirmed = bool(self.confirm(summary))
            if not confirmed:
                self.audit.record(name, args, "confirm-declined",
                                  verdict.reason, confirmed_by_user=False)
                return ("The user said NO. The action was NOT performed — "
                        "nothing was written, sent, or changed. Tell them "
                        "plainly it didn't happen, don't imply it did, and "
                        "don't retry.")

        try:
            result = tool.fn(**args)
        except TypeError as e:
            self.audit.record(name, args, verdict.risk.value,
                              f"bad arguments: {e}", confirmed_by_user=confirmed)
            return f"error: bad arguments for {name}: {e}"
        except Exception as e:
            self.audit.record(name, args, verdict.risk.value,
                              f"tool error: {e}", confirmed_by_user=confirmed)
            return f"error: {name} failed: {e}"

        self.audit.record(name, args, verdict.risk.value, verdict.reason,
                          result_summary=str(result)[:300],
                          confirmed_by_user=confirmed)
        return str(result)

    @staticmethod
    def _describe(name: str, args: Dict) -> str:
        """Human-hearable one-liner for spoken confirmation."""
        arg_text = ", ".join(f"{k} {v}" for k, v in list(args.items())[:3])
        return f"I want to run {name.replace('_', ' ')} with {arg_text}. Should I go ahead?"

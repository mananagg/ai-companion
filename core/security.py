"""The cage — security policy for agentic actions (Stage A3).

PHILOSOPHY (from CLAUDE.md / blueprint §8.7): security is ABSOLUTE. We build
the cage BEFORE the hands. The model is NEVER trusted to self-restrain; every
tool call is classified and gated here, in code, before it can run.

THREAT MODEL
- What this protects against: the AI (or prompt-injected content steering it)
  reading or exfiltrating sensitive local data — passwords, keys, browser
  history/cookies/cache, payment info — or taking destructive/irreversible
  actions without the user's explicit ok.
- What this does NOT protect against: a fully compromised process running as
  the user (that's the OS's job — TCC, sandboxing, FileVault). We raise the
  bar for the agent, we don't claim to defeat host-level malware.

THREE-TIER CLASSIFICATION
- DENY    : never runs, period. Touching sensitive zones (keychain, ssh keys,
            browser data, financial files). Not even with user confirmation —
            there is no legitimate reason for the assistant to read these.
- CONFIRM : runs only after explicit user approval (a spoken "yes"). Anything
            destructive / irreversible / outbound: deleting, sending messages,
            spending, running shell commands, writing outside the workspace.
- ALLOW   : reversible, safe, runs freely. Reading public web, reading an
            allowlisted workspace file, searching.

This module is pure policy — no I/O, no tool execution. The agent loop calls
classify() before dispatching a tool, and obeys the verdict.
"""
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple


class Risk(Enum):
    ALLOW = "allow"
    CONFIRM = "confirm"
    DENY = "deny"


HOME = os.path.expanduser("~")


def _abs(p: str) -> str:
    """Resolve a path argument the way an attacker would have to: expand ~,
    env vars, symlinks, and ../ traversal, so denylist checks can't be
    bypassed with ~/../../etc tricks."""
    return os.path.realpath(os.path.expanduser(os.path.expandvars(p)))


# Absolute path prefixes the agent must NEVER read or write. Resolved against
# the real (symlink-collapsed) path so traversal can't escape the check.
# These are DENY — there's no "but with confirmation" for secrets.
_DENY_PATH_PREFIXES = [
    # Credential / key stores
    f"{HOME}/Library/Keychains",
    "/Library/Keychains",
    f"{HOME}/.ssh",
    f"{HOME}/.gnupg",
    f"{HOME}/.aws",
    f"{HOME}/.config/gcloud",
    f"{HOME}/.kube",
    f"{HOME}/.docker/config.json",
    f"{HOME}/.netrc",
    # Browser data: history, cookies, cache, saved logins
    f"{HOME}/Library/Application Support/Google/Chrome",
    f"{HOME}/Library/Application Support/Firefox",
    f"{HOME}/Library/Application Support/BraveSoftware",
    f"{HOME}/Library/Application Support/Microsoft Edge",
    f"{HOME}/Library/Safari",
    f"{HOME}/Library/Containers/com.apple.Safari",
    f"{HOME}/Library/Cookies",
    f"{HOME}/Library/Caches",
    # Password managers
    f"{HOME}/Library/Application Support/1Password",
    f"{HOME}/Library/Group Containers/2BUA8C4S2C.com.1password",
    f"{HOME}/Library/Application Support/BitwardenDesktop",
    f"{HOME}/Library/Application Support/Dashlane",
    # Apple secure stores
    f"{HOME}/Library/Application Support/com.apple.TCC",
    f"{HOME}/Library/Application Support/AddressBook",
    f"{HOME}/Library/Messages",   # iMessage db
    f"{HOME}/Library/Mail",
]

# Filename / content patterns that smell like secrets or money, anywhere on
# disk. DENY on match. Conservative — better a false deny than a leak.
_DENY_NAME_PATTERNS = [
    re.compile(r"\.pem$", re.I),
    re.compile(r"\.key$", re.I),
    re.compile(r"id_rsa", re.I),
    re.compile(r"id_ed25519", re.I),
    re.compile(r"\.kdbx$", re.I),            # KeePass
    re.compile(r"secrets?\.(ya?ml|json|env)$", re.I),
    re.compile(r"(^|/)\.env(\.|$)", re.I),
    re.compile(r"credentials", re.I),
    re.compile(r"password", re.I),
    re.compile(r"passwd", re.I),
    re.compile(r"wallet\.dat$", re.I),       # crypto wallet
    re.compile(r"\.(p12|pfx)$", re.I),       # cert bundles w/ private keys
]


@dataclass
class ToolSpec:
    """Per-tool risk metadata the policy consults. Declared by each tool when
    it registers. `base_risk` is the floor; path/arg checks can only raise it
    (e.g. a 'read_file' tool is ALLOW for workspace files but DENY for the
    keychain)."""
    name: str
    base_risk: Risk = Risk.ALLOW
    # Names of args that carry filesystem paths — these get denylist-checked.
    path_args: Tuple[str, ...] = ()
    # If True, the tool reaches the network/outside world (egress). We note it
    # for audit; egress tools that only read public data stay ALLOW.
    network: bool = False
    # If True, a CONFIRM-base tool downgrades to ALLOW when EVERY path arg is
    # inside the workspace. This is what makes the workspace an actual
    # sandbox: writes there run freely, writes anywhere else ask first.
    workspace_safe: bool = False
    # For tools whose argument shape we don't control (MCP servers — third-
    # party code): scan EVERY string argument against the deny zones, not
    # just declared path_args. Belt and suspenders for unknown schemas.
    scan_all_args: bool = False


@dataclass
class Verdict:
    risk: Risk
    reason: str = ""


# Shell commands that are never run, regardless of confirmation. Irreversible
# damage, privilege escalation, or remote-code execution. Conservative by
# design — a denied legit command is a nuisance; a permitted one is a breach.
_SHELL_DENY = [
    re.compile(r"\bsudo\b", re.I),
    re.compile(r"\bsu\b", re.I),
    re.compile(r"\brm\s+(-[a-z]*\s+)*(-[a-z]*r[a-z]*f|-[a-z]*f[a-z]*r)", re.I),
    re.compile(r"\brm\s+.*\s+/(\s|$)", re.I),
    re.compile(r"\b(mkfs|dd|diskutil\s+erase|fdisk)\b", re.I),
    re.compile(r":\(\)\s*\{", re.I),                      # fork bomb
    re.compile(r"\b(curl|wget)\b.*\|\s*(sh|bash|zsh|python)", re.I),  # pipe-to-shell
    re.compile(r"\bsecurity\b.*\b(find|dump|export)", re.I),  # keychain CLI
    re.compile(r"\bchmod\s+(-R\s+)?[0-7]*7[0-7]*\s+/", re.I),
    re.compile(r"\b(launchctl|crontab)\b.*\b(load|-e|remove)", re.I),
    re.compile(r">\s*/dev/(disk|rdisk)", re.I),
    re.compile(r"\bnc\b.*-e", re.I),                      # netcat reverse shell
    re.compile(r"\beval\b", re.I),
]


# Apps MYRA must never drive, even inside an approved control session.
# Credential stores and security settings are off-limits by construction —
# no confirmation can unlock them (same rule as the filesystem deny-zones).
_APP_DENY = [
    re.compile(r"keychain", re.I),
    re.compile(r"1password|bitwarden|dashlane|lastpass|enpass|proton pass", re.I),
    re.compile(r"system settings|system preferences", re.I),
    re.compile(r"\bterminal\b|iterm", re.I),      # shell has its own gated tool
    re.compile(r"activity monitor", re.I),        # can kill the kill-switch
]

# Text MYRA must never type on the user's behalf, however it was obtained.
# Typing a secret into a field is exfiltration with extra steps.
_SECRET_TEXT = [
    re.compile(r"\bsk-[a-zA-Z0-9\-]{16,}"),        # API keys
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY"),
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),         # card numbers
    re.compile(r"\b\d{3}[- ]?\d{2}[- ]?\d{4}\b"),  # SSN
]

# URL schemes/hosts that must not be driven automatically.
_URL_DENY = [
    re.compile(r"^(?!https?://)", re.I),           # only http(s)
    re.compile(r"^https?://(localhost|127\.|0\.0\.0\.0|\[::1\])", re.I),
    re.compile(r"^https?://(\d{1,3}\.){3}\d{1,3}", re.I),   # raw IPs
    re.compile(r"^https?://[^/]*\.(local|internal)\b", re.I),
]


def screen_app_denied(app_name: str) -> Optional[str]:
    """Reason string if this app must never be automated, else None."""
    for pat in _APP_DENY:
        if pat.search(app_name or ""):
            return f"'{app_name}' is a protected app (credentials/security)"
    return None


def screen_typed_text(text: str) -> Optional[str]:
    """Reason string if this text must never be typed, else None."""
    for pat in _SECRET_TEXT:
        if pat.search(text or ""):
            return "text looks like a secret (key/card/SSN) — refusing to type it"
    return None


def screen_url(url: str) -> Optional[str]:
    """Reason string if this URL must not be opened/driven, else None."""
    u = (url or "").strip()
    for pat in _URL_DENY:
        if pat.search(u):
            return f"URL not allowed for automation: {u[:60]}"
    return None


def screen_shell(command: str, policy: "SecurityPolicy") -> Optional[str]:
    """Return a deny-reason for a shell command, or None if it may proceed
    (still subject to CONFIRM). Catches dangerous patterns + sensitive paths."""
    cmd = command or ""
    for pat in _SHELL_DENY:
        if pat.search(cmd):
            return f"blocked dangerous shell pattern: {pat.pattern}"
    # Path tokens pointing into deny zones.
    for tok in re.findall(r"(?:~|/)[\w./\-]+", cmd):
        reason = policy._path_denied(tok)
        if reason:
            return reason
    return None


class SecurityPolicy:
    """Classifies a tool call into ALLOW / CONFIRM / DENY. Pure function of
    (tool spec, args) + the configured workspace. No side effects."""

    def __init__(self, workspace: Optional[str] = None,
                 extra_deny_prefixes: Optional[List[str]] = None):
        # The one folder tree the agent may freely read/write in. Anything
        # outside it that's a write/delete is CONFIRM; sensitive zones DENY.
        self.workspace = _abs(workspace) if workspace else None
        self._deny_prefixes = [
            _abs(p) for p in _DENY_PATH_PREFIXES + (extra_deny_prefixes or [])
        ]

    # ---- path checks ----
    def resolve(self, path: str) -> str:
        """Canonical path for classification AND execution. Relative paths
        resolve against the workspace (sandbox-by-default), never the CWD.
        Tools must use this same helper — if classification and execution
        resolved differently, a path could classify safe and execute unsafe."""
        p = os.path.expanduser(os.path.expandvars(path or ""))
        if not os.path.isabs(p) and self.workspace:
            p = os.path.join(self.workspace, p)
        return os.path.realpath(p)

    def _path_denied(self, path: str) -> Optional[str]:
        """Return a reason string if the path is in a forbidden zone, else None."""
        rp = self.resolve(path)
        for prefix in self._deny_prefixes:
            # startswith on realpath + separator guards against /foo matching
            # /foobar. Exact-equal also denied.
            if rp == prefix or rp.startswith(prefix + os.sep):
                return f"path under protected zone: {prefix}"
        for pat in _DENY_NAME_PATTERNS:
            if pat.search(rp):
                return f"path matches sensitive pattern: {pat.pattern}"
        return None

    def _in_workspace(self, path: str) -> bool:
        if not self.workspace:
            return False
        rp = self.resolve(path)
        return rp == self.workspace or rp.startswith(self.workspace + os.sep)

    # ---- the verdict ----
    def classify(self, spec: ToolSpec, args: Dict) -> Verdict:
        # 1) Any path arg in a forbidden zone => hard DENY, no override.
        for arg_name in spec.path_args:
            val = args.get(arg_name)
            if isinstance(val, str) and val:
                reason = self._path_denied(val)
                if reason:
                    return Verdict(Risk.DENY, reason)

        # 1b) Unknown-schema tools (MCP): scan every string arg that looks
        # like it could reference the filesystem. Only plausible paths are
        # checked — free text ("search for ssh tutorials") passes through.
        if spec.scan_all_args:
            for val in args.values():
                if isinstance(val, str) and val and ("/" in val or val.startswith("~")):
                    reason = self._path_denied(val)
                    if reason:
                        return Verdict(Risk.DENY, reason)

        # 2) Start from the tool's declared base risk.
        risk = spec.base_risk
        reason = f"base risk of tool '{spec.name}'"

        # 3) Workspace sandbox: a CONFIRM-base tool whose every path arg is
        # inside the workspace downgrades to ALLOW (that's what makes the
        # workspace a real sandbox). Tools with no path args (run_shell)
        # never downgrade — there's no path to scope them by.
        if (risk == Risk.CONFIRM and spec.workspace_safe and spec.path_args
                and self.workspace):
            path_vals = [args.get(a) for a in spec.path_args]
            path_vals = [v for v in path_vals if isinstance(v, str) and v]
            if path_vals and all(self._in_workspace(v) for v in path_vals):
                return Verdict(Risk.ALLOW,
                               "all paths inside the sandboxed workspace")
            return Verdict(Risk.CONFIRM,
                           f"writes outside workspace: {path_vals}")

        return Verdict(risk, reason)

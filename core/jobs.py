"""Background jobs — MYRA's digital-worker runtime (the Perplexity-PC gap).

"Analyze X and write me a report" should not freeze the conversation. A Job
is a self-contained agent loop — its own goal, transcript, and tool access
through the SAME security cage — that advances in time slices while MYRA
keeps chatting, and lands its deliverable as a file in the workspace.

SCHEDULING (single-GPU reality): the local MLX model belongs to the main
thread, so jobs are time-sliced on it — dialogue calls tick() when idle
(before each listen and on silence timeouts), advancing one round at a time.
Talking slows jobs slightly; an idle machine grinds through them. When the
cloud Thinker lands, jobs get their own parallel calls and this same runtime
becomes truly concurrent — the interface doesn't change.

SECURITY: jobs run with confirm=None → anything requiring a spoken yes is
FAIL-CLOSED in the background and reported in the deliverable instead. The
deny-zones and audit log apply unchanged. A job can never do in the dark
what MYRA couldn't do to your face.
"""
import re
import threading
import time
import uuid
from typing import Dict, List, Optional

_FINAL = re.compile(r"\bFINAL\s*:\s*", re.IGNORECASE)

_JOB_SYSTEM = """You are MYRA's background worker on ONE task:

{goal}

Work it step by step with your tools (search, fetch pages, read/write files).
Be thorough and factual — never invent data; if something can't be verified,
say so in the deliverable. When (and only when) the task is complete, output:
FINAL: <the complete deliverable text — well-organized prose>"""


class Job:
    def __init__(self, goal: str, max_rounds: int):
        self.id = uuid.uuid4().hex[:8]
        self.goal = goal.strip()
        self.status = "queued"            # queued | running | done | failed
        self.rounds = 0
        self.max_rounds = max_rounds
        self.result_path: Optional[str] = None
        self.error: Optional[str] = None
        self.created = time.time()
        self.messages: List[dict] = [
            {"role": "system", "content": _JOB_SYSTEM.format(goal=self.goal)},
            {"role": "user", "content": "Begin. Work autonomously."},
        ]

    def summary(self) -> str:
        s = f"[{self.id}] {self.goal[:60]} — {self.status}, round {self.rounds}/{self.max_rounds}"
        if self.result_path:
            s += f", saved to {self.result_path}"
        if self.error:
            s += f", error: {self.error}"
        return s


class JobManager:
    """Owns the job queue. tick() MUST be called from the thread that owns
    the LLM (the dialogue main thread) — see module docstring."""

    def __init__(self, agent, workspace: str, max_rounds: int = 12,
                 max_active: int = 3):
        self.agent = agent
        self.workspace = workspace
        self.max_rounds = max_rounds
        self.max_active = max_active
        self.jobs: Dict[str, Job] = {}
        self._announcements: List[str] = []
        self._lock = threading.Lock()

    # ---- API used by tools ----
    def start(self, goal: str) -> str:
        with self._lock:
            active = sum(1 for j in self.jobs.values()
                         if j.status in ("queued", "running"))
            if active >= self.max_active:
                return (f"error: {active} jobs already active (max "
                        f"{self.max_active}); ask me to check their status.")
            job = Job(goal, self.max_rounds)
            self.jobs[job.id] = job
        return (f"Job {job.id} started in the background. I'll keep working "
                "on it between our exchanges and say when it's done.")

    def status(self) -> str:
        with self._lock:
            if not self.jobs:
                return "no background jobs"
            return "\n".join(j.summary() for j in
                             sorted(self.jobs.values(),
                                    key=lambda j: j.created))

    def pop_announcements(self) -> List[str]:
        with self._lock:
            out, self._announcements = self._announcements, []
            return out

    # ---- scheduling ----
    def tick(self, llm) -> bool:
        """Advance ONE round of the oldest runnable job. Returns True if any
        work was done. Called only from the LLM-owning thread."""
        with self._lock:
            job = next((j for j in sorted(self.jobs.values(),
                                          key=lambda j: j.created)
                        if j.status in ("queued", "running")), None)
        if job is None:
            return False
        job.status = "running"
        job.rounds += 1
        try:
            self._run_round(job, llm)
        except Exception as e:
            job.status = "failed"
            job.error = str(e)[:200]
            self._announce(f"The background task '{job.goal[:50]}' failed: "
                           f"{job.error}")
        if job.status == "running" and job.rounds >= job.max_rounds:
            # Out of budget — salvage whatever the transcript holds.
            self._finish(job, self._salvage(job), exhausted=True)
        return True

    def _run_round(self, job: Job, llm):
        from .agent import parse_tool_calls
        tools = self.agent.llm_schemas() if self.agent else None
        full = "".join(llm.stream(job.messages, tools=tools))
        job.messages.append({"role": "assistant", "content": full})

        m = _FINAL.search(full)
        if m:
            self._finish(job, full[m.end():].strip())
            return
        calls = parse_tool_calls(full) if self.agent else []
        if not calls:
            job.messages.append({"role": "system", "content": (
                "No tool call and no FINAL. Either call a tool to make "
                "progress or output FINAL: with the complete deliverable.")})
            return
        for c in calls:
            result = self.agent.execute(c["name"], c["arguments"])
            job.messages.append({"role": "tool", "name": c["name"],
                                 "content": result})

    def _salvage(self, job: Job) -> str:
        texts = [m["content"] for m in job.messages if m["role"] == "assistant"]
        return ("(Round budget exhausted — best available result)\n\n"
                + (texts[-1] if texts else "no output produced"))

    def _finish(self, job: Job, deliverable: str, exhausted: bool = False):
        import os
        safe = re.sub(r"[^\w\- ]", "", job.goal)[:40].strip().replace(" ", "-")
        path = os.path.join(self.workspace, f"job-{safe or job.id}.md")
        with open(path, "w") as f:
            f.write(f"# {job.goal}\n\n{deliverable.strip()}\n")
        job.status = "done"
        job.result_path = path
        note = "hit its round budget — partial result" if exhausted \
            else "is finished"
        self._announce(f"Your background task '{job.goal[:50]}' {note}. "
                       f"The write-up is saved as {os.path.basename(path)} "
                       "in my workspace.")

    def _announce(self, text: str):
        with self._lock:
            self._announcements.append(text)

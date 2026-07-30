# Tools and agents — what exists, and what it actually does

Audited by calling every tool for real on 2026-07-30 (`/tmp/tool_audit.py`).
Re-run it after adding a tool; a tool nobody has called is a tool that
doesn't work yet.

## How many agents are there? One.

Being precise, because "agents" is doing a lot of work in most pitches:

| Thing | What it is | Count |
|---|---|---|
| `AgentLoop` (`core/agent.py`) | The one loop: model proposes a tool call → security cage screens it → it runs → result goes back. Everything below is a tool it can reach. | **1** |
| `JobManager` (`core/jobs.py`) | Background tasks, time-sliced on the LLM thread. Same cage. Produces files in the workspace. | 1 runtime, 0 running |
| `ControlSession` (`core/control.py`) | Bounded screen/browser takeover: one spoken confirm, step budget, timeout. | on demand |
| `CommandRouter` (`core/commands.py`) | The zero-token path. Not an agent — no model involved, by design. | 10 intents |

There are **no specialist sub-agents**. No researcher agent, no coder agent,
no email agent. One loop, many tools. That is deliberate for now: multiple
agents multiply cost and failure modes, and we don't yet have a task that
needs delegation. When one appears, `JobManager` is where it goes.

## Tools — 30 registered

**Verified working (14/14 auto-testable):**

| Tool | Achieves | Verified |
|---|---|---|
| `web_search` | Live web search | ✅ |
| `fetch_page` | Read a URL as text | ✅ |
| `stock_price` | Live market quote (NVDA 193.95 at audit) | ✅ |
| `get_news` | Current headlines, relevance-checked | ✅ |
| `get_weather` | Current conditions (arg is `place`) | ✅ |
| `write_file` | Write inside the sandbox | ✅ |
| `read_file` | Read a file back | ✅ |
| `list_dir` | List the workspace | ✅ |
| `set_volume` | Read/set system volume, absolute or relative | ✅ |
| `play_music` | Play/pause/next/previous across players | ✅ |
| `notes_list` | List Apple Notes | ✅ |
| `calendar_list` | List calendar events | ✅ |
| `job_status` | Background job status | ✅ |
| `record_feedback` | Log feedback to disk | ✅ |

**Not auto-tested — real side effects, tested by hand instead (16):**
`notes_create`, `reminder_create`, `calendar_create`, `set_alarm`,
`open_app`, `open_path`, `start_job`, `set_persona`, `note_about_user_style`,
`start_control`, `stop_control`, `browser_open`, `browser_read`,
`browser_click`, `browser_type`, `app_click`, `app_type`, `app_key`.

The `browser_*` and `app_*` family only work inside an open control session
(`start_control`), which requires a spoken confirm — that gate is the point,
so they can't be exercised unattended.

## Deterministic intents — 10 (zero tokens)

`play_specific`, `play_anything`, `pause_music`, `next_track`,
`previous_track`, `resume_music`, `volume_absolute`, `volume_up`,
`volume_down`, `mute`, `open_url`, `open_app`.

## Loops — 0

Nothing self-improving exists. `tests/convo_test.py` (41 checks) is a
regression harness, not a loop. The tester-agent idea — a second model that
drives MYRA, scores the replies, and produces preference data — is still
unbuilt and needs a working cloud key to be worth starting.

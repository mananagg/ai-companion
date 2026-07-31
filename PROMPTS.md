# Prompt log

What Manan asked for, in order, and what came of it. Kept because the *asks*
are the product spec — several of the best architectural decisions here
(deterministic commands, the wake gate, owning the voice) started as a
sentence in a message, not as a plan in a doc.

Prompts are recorded close to verbatim where the wording matters. Outcomes
link to the code or to [BUGS.md](BUGS.md) where the reasoning lives.

---

## 2026-07-31

**"AttributeError: 'FallbackTTS' object has no attribute 'speak'"** + logs of
Whisper looping on background noise.
→ Both fixed; wrapper-completeness and transcript-plausibility are now pinned
as regressions.

**"I want to test every other deterministic tool we've setup, every action"**
→ `python run.py --selftest`. Runs every deterministic action through the
SAME path a spoken sentence takes, plus seven sentences that must NOT fire,
and restores volume/playback afterwards. First run: **21/21**.


**"I killed the app through terminal, but it came back on"**
→ Working as designed (launchd KeepAlive), but with no way to override it.
Added `--stop` / `--start` / `--restart`. Microphone confirmed working:
`receiving audio`, and she woke on a spoken phrase.


**"didn't reproduce 'Myra would like to access the microphone' … instead I
got a notification — Support ending for intel-based apps"**
→ That notice was the clue: macOS was seeing *Python*, because our bundle's
executable `exec`d the system interpreter and threw away the app identity.
The interpreter now lives inside the bundle. (The Intel warning itself is
cosmetic — she runs arm64 natively.)


**"NameError: name 'build_app_bundle' is not defined"**
→ My own cleanup deleted it (it sat inside the line range I removed), and my
restore silently reverted the code-signing with it. Fixed, and the battery
now statically verifies that every name used in `core/` actually exists.


**"no option with '+' sign in settings"**
→ Correct — the Microphone pane isn't user-editable; it lists only apps that
have requested access. Ours never could: the bundle was unsigned, so TCC
attributed the request to the Python framework. Now ad-hoc signed.

**"keep removing the useless lines code from codebase"**
→ 850 lines removed: the entire Swift app (superseded by the in-process
ring), its service plumbing, unused functions and imports.


**"I'm seeing the bright ring show up, but no audio from her. No response."**
→ Root cause found by running the same code foreground vs launchd: the
service gets NO microphone at all. macOS won't grant one to a bare `python`
under launchd — silently. Now runs from a real .app bundle; the one-time
permission grant is yours to make.


**"there's the bug ... Myra is not waking up through wakeword"** — with a log
showing repeated empty transcripts and faster_whisper matmul warnings.
→ Wake detector was using the main engine's precision-tuned settings (VAD on,
low no-speech threshold), which discard exactly the marginal audio a detector
needs. Made configurable + permissive wake profile, plus a fallback to the
accurate model so the phrase can't be missed. Could not reproduce the empty
transcripts synthetically — said so rather than claiming a fix.

## 2026-07-30

**"The ring is not waking up with wakeword. Fix this. Tell me what's the core
issue?"**
→ `pump()` ran once per turn while `_one_turn()` blocked for the whole cycle,
so the ring only repainted between turns. Now pumped per audio frame.

**"why are we introducing so many bugs every now & then?"**
→ Answered honestly: most are integration seams, not logic errors, and the
pattern is that each new layer is verified in isolation but not against a
live run. See the note at the top of this log.

**"she is not telling the current time"** / **"didn't play anything on
spotify"** / **HF warning still there**
→ All three fixed; see BUGS.md.


**"kept repeating time, even after first iteration. Why does this keep
happening? This bug has been there for a while now."**
→ Root cause found: a nudged small model copies the last `tool_call` in the
transcript. `_stale_repeat()` drops calls whose arguments have nothing to do
with what was just said. Also fixed the two bugs that led into it: clock
questions triggering a web search, and "let's ..." missing the zero-token
path.

**"she woke up after few seconds, much more delay than earlier"**
→ Measured: 1.4-2.1s per utterance to transcribe with whisper-large while
asleep. Added `wake.fast_stt` (tiny model, ~0.05s) for the phrase check only.


**"Why are we using xcode at all for the UI? … Need to kill this current
ring."**
→ Killed it, and removed the reason it existed: `core/overlay.py` draws the
ring in-process with PyObjC. No Xcode, no second process, no orphan.


**"The UI service is not working … the UI is not popping up"**
→ Everything was working except the app was never launched.
`--install-service` now installs the ring too; `--service-status` reports the
whole chain.

**"add a cursor afterwards, that takes over the screen, and explains the
screen to user"** — explain a video/diagram; teach an app by doing.
→ Researched and planned in [UPCOMING.md](UPCOMING.md). More primitives exist
than expected (capture, local vision, locate, pointer overlay, bounded
takeover); what's missing is session continuity and a redaction gate before
any pixels reach a cloud model.


**"I want myra to wake up with wakeword, without having me to run the script
in terminal again and again"**
→ `core/service.py`: a launchd LaunchAgent. She starts at login and sits
asleep until the phrase. `run.py --install-service`.

**"Fish voice is … using multiple voices, in mid sentences"**
→ Empty `voice_id`; Fish picks per request and we synthesise per sentence.
`run.py --audition` to choose one.

**"playing songs in spotify is working, but it is not changing the songs as
requested"** — plus multi-app routing, next/previous context, and the
not-available-here edge case.
→ `core/music.py`.

**"for spotify creds, I didn't understand that. Does it need my spotify login
creds?"**
→ No. App-only developer credentials (client id/secret) that identify MYRA to
Spotify's *search* API. No account access, no password, no library access.

## 2026-07-29

**"not able to use fish audio - asking for payment … S2.1 pro is free for
developers"**
→ Switched to `s2.1-pro-free`. Verified live: real audio, first working TTS
call this week.

**"when one tts doesn't work, we need to auto-switch to other service … so
user doesn't feel stuck"**
→ `FallbackTTS`, chain ends at the OS voice which cannot fail.

**"keep a log of all the commands"**
→ [COMMANDS.md](COMMANDS.md).

**"why companies are not building something like Myra … I need to get my
friend on board"** — with the worries: can the cost be justified, is there a
differentiator, will people come back daily.
→ [PITCH.md](PITCH.md). Short version: they ARE building it (Tesla Digital
Optimus, xAI voice agents) but it cannibalises their app/ads business,
always-listening is a regulatory event at their scale, and per-minute
economics don't survive a billion users. The cost architecture is the moat,
not the worry — $5/month heavy use vs $4-12 per HOUR at industry rates. The
real open risk is daily habit, and the answer to that is proactivity, which
is the next thing to build.


**"let's do the wake word and speaker verification next"**
→ `core/wake.py`. Three stages (detector → verifier → activation),
text-dependent speaker verification, threshold calibrated at enrollment.
`python run.py --enroll`.

**"how do I check which voice is set for fish audio or elevenlabs … and how
to change it"** — plus the intent to clone a voice later, after beta.
→ `python run.py --voices`. Lists the voice in use (`*`) and the alternatives
for whichever engine is configured.

**"providers are currently consuming so much tokens … I cannot spend $1000s
just for testing"**
→ This is the through-line of the whole week. Answer so far: deterministic
commands (0 tokens), prompt caching, a spend meter, the local/cloud router,
and a cheaper provider via `openai_compat`.

**"Have we updated our Qwen 2.5-7b yet? … as is, it is useless"**
→ Upgraded to Qwen3.5-9B-MLX-4bit, plus a documented hardware ladder
(4B / 9B / 35B-A3B MoE).

**"Give me stats on how many perfectly working agents we have now …"**
→ Answered honestly: one agent loop (not several), 30 tools, 10 deterministic
intents, 40 battery checks, **zero** training loops. The tester-agent loop we
discussed has never been built.

**"let's keep a log of every bug we are encountering and what we are doing to
solve it, and the reasoning behind it"**
→ [BUGS.md](BUGS.md). Symptom → cause → fix → *why this fix and not the
alternative*.

**"check out 'Fish Audio' … 5x cheaper"** — with the strategic point that Fish
trained their own model, raised $52M, and now competes with the incumbents;
"with Myra, my aim is exactly that".
→ `FishAudioTTS` added. Also the pushback in `CONTEXT.md`: Fish trained a
*speech* model (sub-1B params); an LLM competitive with Sonnet is 2–3 orders
of magnitude more. Own the small models (voice, wake word, intent), rent
reasoning.

**"for API call, claude is using too many tokens … can we use kimi3 instead"**
→ `openai_compat` engine. Kimi K2.6 at $0.55/$2.65 vs Sonnet 5 at $2/$10.

**"if we can use deterministic rules for … notes, playing music, opening a
file/app … that is a game changer"**
→ Correct, and now built: `core/commands.py` + `commands:` in config.

**"For myra to be always-on, we had a privacy thought … use Apple's siri model
(detector, verifier, activation)"**
→ Became the wake-word design above.

---

## 2026-07-28

**"We cannot ship a product where users have to depend entirely on claude api
and spend 1000s just to have few minutes conversation"**
→ Deterministic command layer; the three-tier cost architecture in
`CONTEXT.md`.

**"my usage credits are gone for API. $5 are used with just little
conversation. but you said, it'll last super super long"**
→ Fair criticism; I had not done the arithmetic. Cause was ~4.4k tokens of
tool schemas + persona re-sent uncached on every call. Prompt caching, spend
meter, router.

**"Still not opening spotify, not playing any song"** (several rounds)
→ Root causes, in order found: no `play_music` tool existed at all; patterns
too rigid for speech; patterns anchored against whole utterances. All in
BUGS.md.

**"the local model is really dumb … hallucinating everything"**
→ True. Led to the deterministic layer, the honesty-gate widening, and
eventually the model upgrade.

---

## 2026-07-27 and earlier

**"Read CONTEXT.md, CLAUDE.md, and the blueprint, then let's continue from
Stage A1"** — the session opener.

**"the voice is very robotic"** / **"it takes phantom input when I'm silent"**
→ A1.5: Kokoro, Silero VAD, echo cancellation.

**"why are we hardcoding airpods? the user should be able to connect with any
audio device"**
→ Device selection by config, no hardcoded names. This became a standing rule.

**"I want to achieve that [interactive, not one-message-at-a-time]"**
→ Full-duplex engine, barge-in.

**"Make sure these commands are safe … no reading into passwords, no history
check, no cache read"**
→ The security cage: deny zones, confirm-before-harm, tamper-evident audit
log. Standing constraint on everything since.

**"Think of yourself as the best software engineer on planet earth … We need
to ship beta version today"**
→ Beta packaging pass; README honesty section.

**"Myra got the wrong price again"** (repeatedly)
→ The deterministic-prefetch pattern: code fetches authoritative data, the
model only phrases it. Now the core reliability principle.

**"why do I have to write duplex again and again, why can't we make it full
duplex by default?"**
→ Made default.

**"Don't give me deep/detailed explanations. Stay precise, concise."**
→ Standing instruction on how these replies should read.

# Why MYRA, and why now

Written to answer three questions honestly: why the incumbents aren't
building this, what makes it defensible, and whether the economics work.
Numbers are computed from this repo's real configuration, not estimated.

---

## 1. The cost question — this is the answer, not the worry

The instinct is that tokens make an always-on companion impossible. That's
true of the naive build, and it's why nobody has shipped one well.

Measured, per spoken turn:

| Setup | $/turn | Turns per $5 |
|---|---:|---:|
| Sonnet 5, no caching *(what burned the first $5)* | $0.0279 | 179 |
| Sonnet 5, prompt-cached | $0.0121 | 411 |
| Kimi K2.6, prompt-cached | **$0.0045** | **1,116** |

But per-turn price is the small win. The structural win is that **most turns
never reach a model at all**:

- **Tier 1 — deterministic commands ($0).** "Play some music", "turn it up",
  "open Spotify" are pattern→action. Code runs the tool and speaks the tool's
  *real* result. No model, no tokens, and structurally incapable of claiming
  it did something it didn't.
- **Tier 2 — local model ($0).** Small talk on-device.
- **Tier 3 — cloud (paid).** Reasoning, ambiguity, multi-step tool use.
- **Tier 0 — asleep ($0).** The wake gate means an idle companion costs
  nothing and transcribes nothing.

A realistic heavy day — 200 turns, half of them commands:

| | Cost |
|---|---:|
| MYRA, heavy day | **$0.18/day → $5.37/month** |
| MYRA, light day | $0.045/day → $1.34/month |
| Industry voice-agent benchmark ($0.07–0.21/min) | **$4.20–$12.60 per _hour_** |

That gap is the moat. A competitor paying per-minute rates *cannot* be
always-on. We can. The cost architecture isn't a constraint we're working
around — it's the thing that makes the category possible, and it took a week
of hard bugs to build (see [BUGS.md](BUGS.md)).

---

## 2. Why aren't the big companies doing this?

They are — partially — and the honest version of this argument matters more
than a dismissive one.

**What they're actually building.** Tesla's *Digital Optimus* is an agent that
watches the screen and controls the computer in real time. xAI shipped a
Voice Agent Builder. Google is moving the same direction. Musk's own framing:
*"In the future, there will be no operating system, no apps. Your phone will
just display pixels and emit sound."*

So the thesis is not contrarian. What's contrarian is **who can execute it**:

1. **It cannibalises their business.** "No OS, no apps" is an existential
   threat to the App Store, to search ads, to screen time. Apple and Google
   earn money from the layer a voice OS deletes. They will build voice as a
   *feature that routes into their apps* — never as the thing that replaces
   them.
2. **Always-listening at a billion users is a regulatory event.** For us it's
   a design problem (solved locally: detector → verifier → activation, nothing
   leaves the device until the wake word is verified). For them it's a
   congressional hearing.
3. **Unit economics don't survive their scale.** At $0.07–0.21/min they cannot
   give this to a billion users. They need our cost floor before they can
   ship, and their incentive is to sell tokens, not to eliminate them.
4. **A companion needs an opinion.** A personality that pushes back, remembers,
   and acts on your machine is a brand liability at their scale — one bad
   action is a headline. They will ship something deliberately characterless.
5. **It cuts across their org chart.** Audio + OS control + agents + memory +
   personality in one product is four orgs at Google. It's one repo here.

**What everyone else is doing:** building agents and integrating them. Nobody
is building the single audio-first interface that manages everything behind
it. That's the gap.

---

## 3. Where's the differentiator?

Not "an assistant that does tasks" — that's crowded. Three things, in order
of defensibility:

1. **Relationship and continuity.** She remembers you across sessions, has a
   personality that adapts to how you actually talk, and holds a real
   conversation — full-duplex, interruptible. ChatGPT and Perplexity are
   *sessions*; MYRA is a *continuous relationship*. That's the *Her* thesis
   and it's the reason someone opens her daily without a task in mind.
2. **Cost architecture** (above). It's an engineering asset, not a slogan.
3. **Local-first and honest.** Memory never leaves the machine. Actions are
   caged (deny zones, confirm-before-harm, tamper-evident audit log). She
   cannot claim to have done something she didn't — the honesty gate is code,
   not a prompt.

**The daily-habit question is the real risk.** Cost is solved; habit isn't.
The honest read: nothing here yet *forces* daily return. The wedge most likely
to create it is the one thing an always-on companion can do that a chat box
structurally cannot — **be present without being asked**: notice you've been
at it for three hours, surface the thing you said you'd do, brief you before
the call you forgot. That's proactivity, and it needs the wake gate and the
job runtime, both of which now exist. It is the next thing to build, and it
is the thing to judge the product on.

---

## 4. vs Perplexity Comet

Comet is a research browser that runs agents for you. It's excellent at that
and it burns credits fast because every action is a model action.

| | Comet | MYRA |
|---|---|---|
| Interface | Browser, typed | Voice, hands-free |
| Memory | Session | Persistent, local |
| Personality | None by design | The product |
| Cost model | Model call per action | Most actions cost $0 |
| Runs when idle | No | Yes (asleep, free) |

Different products. Comet answers questions. MYRA is someone who's there.

---

## 5. What's actually built (no inflation)

Working and covered by 41 automated checks: full-duplex voice with barge-in,
persistent memory with semantic recall, 30 tools behind a security cage, 10
deterministic zero-token commands, layered persona, wake word + speaker
verification, three interchangeable LLM providers, four TTS engines with
automatic failover, background job runtime, screen/browser control.

Not built, and worth saying out loud: no proactivity yet, no email
integration, no packaging/distribution, no self-improvement loop, and the
local model still isn't a good conversationalist. The 9B is a real upgrade
over the 7B but it is not the cloud.

---

## 6. The pitch to an engineer

The interesting problems here are not "call an LLM API". They are:

- Making a voice loop feel like a conversation (barge-in, echo rejection,
  endpointing) — every one of these fought back, and the fixes are in
  [BUGS.md](BUGS.md) with the reasoning.
- Driving cost to near zero without losing quality — a routing and caching
  problem, not a model problem.
- Building a security cage that assumes the model is unreliable, because it
  is.
- Owning the small models where identity lives (voice, wake word, intent)
  while renting the commodity (reasoning). Fish Audio proved the small-model
  path: a sub-1B *speech* model beat ElevenLabs 60/40 and raised $52M. That
  is a reachable target. A frontier LLM is not, and pretending otherwise is
  how this dies.

The bet: the interface layer is up for grabs precisely *because* the people
best positioned to build it are the ones it would cost the most.

# Command log

Every command worth remembering, grouped by what you're trying to do. Kept
current as we go — if a command changes, it changes here.

Prefix everything with the project venv: `.venv/bin/python`, not `python`.

---

## Running her

```bash
.venv/bin/python run.py                 # voice mode (full duplex by default)
.venv/bin/python run.py --text          # same brain, keyboard I/O, no audio
.venv/bin/python run.py --ui            # expose the WebSocket bridge for the Swift app
.venv/bin/python run.py --turn-based    # mic muted while she speaks (if barge-in is twitchy)
```

## Always-on (so the wake word actually works)

She must already be running, asleep, before you say "Hey Myra". Enroll and
enable the wake word first, then:

```bash
.venv/bin/python run.py --install-service    # starts at login, stays resident
.venv/bin/python run.py --service-status     # running? enrolled? mic denied?
.venv/bin/python run.py --stop               # stop her, and STAY stopped
.venv/bin/python run.py --start
.venv/bin/python run.py --restart            # pick up code changes
.venv/bin/python run.py --uninstall-service  # remove her from login entirely
```

**`pkill` will not stop her.** launchd's KeepAlive exists to restart her, so
killing the process only proves the supervisor works. Use `--stop`.

Watch what she's doing without a terminal attached:

```bash
tail -f ~/.ai-companion/logs/myra.log
```

## Killing a stuck ring

The ring is drawn by the core now, so it dies with her. If an OLD Swift-app
ring is still on screen from a previous install:

```bash
launchctl unload -w ~/Library/LaunchAgents/com.myra.ring.plist
```

That agent belonged to the old separate Swift app, which no longer exists —
the core draws its own ring now, so it always dies with her.

## Microphone permission (required for the wake word)

macOS will not give a background service a microphone unless it can attribute
the permission to an app. The service therefore runs from
`~/Applications/MYRA.app`. Grant it once:

```
System Settings > Privacy & Security > Microphone > + > ~/Applications/MYRA.app
```

Then restart her:

```bash
launchctl kickstart -k gui/$(id -u)/com.myra.companion
```

Check it took:

```bash
.venv/bin/python run.py --service-status     # "microphone: receiving audio"
```

## Setup and inspection

```bash
.venv/bin/python run.py --voices        # which voice is in use (*) + alternatives
.venv/bin/python run.py --enroll        # record your wake-word voiceprint
```

## API keys (macOS Keychain — never in the repo)

```bash
security add-generic-password -s myra-fish       -a myra -w 'KEY'   # Fish Audio TTS
security add-generic-password -s myra-elevenlabs -a myra -w 'KEY'   # ElevenLabs TTS
security add-generic-password -s myra-anthropic  -a myra -w 'KEY'   # Claude
security add-generic-password -s myra-kimi       -a myra -w 'KEY'   # Kimi / openai_compat
```

Check one is stored (prints the secret — don't screenshot):

```bash
security find-generic-password -s myra-fish -a myra -w
```

Fix a mistyped service name (the leading-hyphen trap — see BUGS.md):

```bash
security delete-generic-password -s '-myra-fish' -a myra
```

Add `-U` to update an existing entry instead of creating a duplicate:

```bash
security add-generic-password -U -s myra-fish -a myra -w 'NEW_KEY'
```

## Music (so "play X" actually plays X)

Spotify's desktop app can start any track by URI but cannot search, so
resolving a song name needs app-only API credentials (no user login):
create an app at developer.spotify.com/dashboard, then:

```bash
security add-generic-password -s myra-spotify-id     -a myra -w 'CLIENT_ID'
security add-generic-password -s myra-spotify-secret -a myra -w 'CLIENT_SECRET'
```

Without these, "play <song>" can only open a search page — and she'll say so.

## Voice

```bash
.venv/bin/python run.py --audition      # hear every voice say the same line
.venv/bin/python run.py --audition "your own test sentence"
```

Then put the id you liked in `tts.fish.voice_id`. An empty `voice_id` makes
Fish pick a different voice per sentence.

## Testing the deterministic actions

Runs every zero-token command for real — volume, music, transport, apps —
through the same path a spoken sentence takes, then restores what it changed:

```bash
.venv/bin/python run.py --selftest
```

It also asserts that seven near-miss sentences ("what should I play tonight")
do NOT fire. Precision matters as much as coverage.

## Tests

```bash
.venv/bin/python tests/convo_test.py                        # full battery, local model
MYRA_TEST_LLM=anthropic .venv/bin/python tests/convo_test.py  # battery against the cloud
```

The battery takes several minutes on the local model (it rebuilds the engine
twice to test cross-session memory).

## Git

```bash
git pull                                  # before every session
git log --oneline -10                     # what changed recently
git diff --stat                           # what you've touched
```

## Diagnostics

```bash
.venv/bin/python -c "import ast;ast.parse(open('core/dialogue.py').read())"   # syntax check one file
.venv/bin/python -c "from core.factory import TTS_REGISTRY, LLM_REGISTRY; print(list(TTS_REGISTRY), list(LLM_REGISTRY))"
```

Audio devices, when the mic or speaker is wrong:

```bash
.venv/bin/python -c "import sounddevice as sd; print(sd.query_devices())"
```

macOS permissions (Accessibility is needed for app control — typing into
native apps is a *separate* grant from reading the screen):

```
System Settings → Privacy & Security → Accessibility
System Settings → Privacy & Security → Microphone
```

## Switching engines

All in `config.yaml`, no code change:

| What | Key | Options |
|---|---|---|
| Brain | `llm.engine` | `anthropic` · `openai_compat` (Kimi) · `mlx` (local) |
| Voice | `tts.engine` | `fish` · `elevenlabs` · `kokoro` · `mac_say` |
| Voice fallback | `tts.fallback` | ordered list, tried when the primary fails |
| Ears | `stt.engine` | `whisper_mlx` · `parakeet_mlx` · `faster_whisper` |
| Local model | `llm.mlx.model` | 4B (8GB) · 9B (16GB) · 35B-A3B MoE (32GB+) |
| Wake word | `wake.enabled` | `true` after `--enroll` |
| Cost router | `llm.router.enabled` | `true` sends small talk to the local model |

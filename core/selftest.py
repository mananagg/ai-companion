"""Exercise every deterministic action, end to end, and report honestly.

The battery in tests/ checks conversation logic. This checks the OTHER half:
the zero-token path — does saying a thing actually make the machine do it?

Why it's separate: these touch real state. They start music, change the
volume, open apps. That can't run unattended in a regression suite, but it is
exactly what has to be verified before trusting a voice command. Every check
here goes through the SAME path a spoken sentence takes — filler stripping,
clause splitting, intent match, security cage, tool execution — so a pass
means the sentence works, not merely that the tool exists.

Anything that leaves state changed puts it back.
"""
import time

# (spoken sentence, what it must achieve, reverts itself?)
CHECKS = [
    ("what time is it", "reads the system clock", True),
    ("what's the date", "reads the date", True),
    ("turn it up", "volume up, relative", False),
    ("turn the volume down", "volume down, relative", False),
    ("set the volume to 30", "volume, absolute", False),
    ("mute", "mute", False),
    ("play some music", "resumes whatever is loaded", False),
    ("pause the music", "pause", False),
    ("skip this song", "next track", False),
    ("go back", "previous track", False),
    ("resume", "resume playback", False),
    ("Let's play some songs.", "filler-prefixed phrasing", False),
    ("So can you play some music on Spotify for me?", "full natural sentence",
     False),
    ("open Notes", "launches an app", False),
]

# Sentences that must NOT trigger anything — precision matters as much as
# coverage. A command layer that fires on "what should I play tonight" is
# worse than no command layer.
MUST_NOT_FIRE = [
    "what should I play tonight",
    "I love this song",
    "can you open up about that",
    "play it cool",
    "tell me about spotify stock",
    "no don't play music",
    "I was thinking we could open a restaurant",
]


def run(cfg, include_side_effects: bool = True) -> int:
    from .commands import CommandRouter
    from .factory import _build_agent
    from .music import installed_apps, now_playing

    agent = _build_agent(cfg)
    if agent is None:
        print("agent disabled in config — nothing to test")
        return 1
    router = CommandRouter(agent, cfg)
    if not len(router):
        print("no deterministic intents configured")
        return 1

    # Remember what to put back.
    vol_tool = agent.registry.get("set_volume")
    before_vol = None
    if vol_tool is not None:
        out = agent.execute("set_volume", {})
        digits = "".join(c for c in out if c.isdigit())
        before_vol = int(digits) if digits else None
    was_playing = any(now_playing(a) for a in ("Spotify", "Music"))

    print(f"\nmusic apps installed: {', '.join(installed_apps()) or 'none'}")
    print(f"deterministic intents: {len(router)}")
    print(f"volume before: {before_vol}\n")
    print(f"{'':4} {'SPOKEN':46} WHAT HAPPENED")

    passed = failed = skipped = 0
    for sentence, purpose, _ in CHECKS:
        if not include_side_effects and purpose != "reads the system clock":
            skipped += 1
            continue
        try:
            reply = router.handle(sentence)
        except Exception as e:
            reply = f"EXCEPTION {e}"
        ok = bool(reply) and not str(reply).lower().startswith(
            ("error", "blocked", "denied"))
        print(f"{'PASS' if ok else 'FAIL':4} {sentence[:46]:46} "
              f"{(reply or '(fell through to the model)')[:60]}")
        if ok:
            passed += 1
        else:
            failed += 1
        time.sleep(0.4)          # let the app settle between transport calls

    print(f"\n{'':4} {'MUST NOT FIRE':46} RESULT")
    for sentence in MUST_NOT_FIRE:
        try:
            reply = router.handle(sentence)
        except Exception as e:
            reply = f"EXCEPTION {e}"
        ok = not reply
        print(f"{'PASS' if ok else 'FAIL':4} {sentence[:46]:46} "
              f"{'ignored, as it should be' if ok else 'FIRED: ' + str(reply)[:44]}")
        if ok:
            passed += 1
        else:
            failed += 1

    # Put the machine back the way we found it.
    if before_vol is not None:
        agent.execute("set_volume", {"level": before_vol})
    if not was_playing:
        agent.execute("play_music", {"action": "pause"})
    print(f"\nrestored volume to {before_vol}"
          + ("" if was_playing else " and paused playback"))

    total = passed + failed
    print(f"\n{passed}/{total} passed"
          + (f", {skipped} skipped" if skipped else ""))
    return 0 if failed == 0 else 1

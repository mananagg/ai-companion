"""Dialogue strategies — the swappable 'how the conversation flows' layer.

A1 ships StreamingPipelineEngine: a concurrent pipeline that starts speaking
each sentence as soon as the LLM produces it (so it talks before the full
answer exists) and aborts instantly when the user barges in.

A1.5: the pipeline is now *producer/consumer*. A worker thread runs the LLM
stream, splits into sentences, and synthesises each — pushing audio onto a
small bounded queue. The main thread drains the queue and plays. While
sentence N is playing, sentence N+1 is already being synthesised. Net effect:
the inter-sentence gap collapses and the voice stops sounding chopped.

FullDuplexEngine is the placeholder for the real frontier — a PersonaPlex /
Moshi-class speech-to-speech model that listens and speaks at the same time.
It implements the SAME interface, so it drops in without changing anything
above it.
"""
import json
import queue
import re
import threading
import time
from typing import List, Tuple

from .interfaces import DialogueEngine, STTEngine, LLMEngine, TTSEngine, Memory

# Chunk boundary regex. We flush on commas / colons / semicolons too so a
# leading disfluency ("Mhm, …" / "Hmm — …") goes straight to TTS instead of
# waiting for the full sentence end. That short first chunk is the latency-
# hiding device: the user hears the AI start speaking *immediately*, while
# the rest of the response is still being generated. Newlines also flush.
_SENTENCE_END = re.compile(r"(.+?[\.\!\?\,\;\:\n\-—]+)", re.DOTALL)

# Stage directions (*sigh*, *no response*) and markdown emphasis (_word_, `code`)
# leaked into the LLM's spoken output read terribly: Kokoro literally says
# "asterisk no response asterisk". Strip them before they reach the voice path.
# We do NOT modify the text we save to memory — only what gets synthesised.
_UNSPEAKABLE = re.compile(r"\*[^*\n]*\*+|_[^_\n]+_|`[^`\n]+`")
# Markdown structure the model produces after web results, despite the
# persona: [label](url) links, bare URLs, numbered/bulleted list prefixes.
# Spoken form keeps the label, drops the plumbing.
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_BARE_URL = re.compile(r"https?://\S+")
_LIST_PREFIX = re.compile(r"^\s*(?:[-*•]|\d+[\.)])\s+", re.MULTILINE)

# Sentinel placed on the audio queue when the producer is done. Distinct object
# so it can't collide with any legitimate (samples, sr) tuple.
_PRODUCER_DONE = object()


def _flush_sentences(buf: str) -> Tuple[List[str], str]:
    """Pull complete sentences out of buf; return (sentences, remainder)."""
    sentences = []
    last = 0
    for m in _SENTENCE_END.finditer(buf):
        sentences.append(m.group(1).strip())
        last = m.end()
    return sentences, buf[last:]


def _strip_unspeakable(text: str) -> str:
    """Strip stage-direction / markdown noise from a sentence before TTS.
    Links keep their label ([OECD Report](url) → OECD Report); raw URLs and
    list markers disappear entirely."""
    text = _MD_LINK.sub(r"\1", text or "")
    text = _BARE_URL.sub("", text)
    text = _LIST_PREFIX.sub("", text)
    return _UNSPEAKABLE.sub("", text).strip(" :\n\t")


_TOOL_CALL_BLOCK = re.compile(r"<tool_call>.*?(?:</tool_call>|$)", re.DOTALL)


def _strip_tool_calls(text: str) -> str:
    """Remove tool-call machinery from a reply — it's protocol, not speech,
    and must never reach TTS or conversational memory."""
    return _TOOL_CALL_BLOCK.sub("", text or "").strip()


# Words that, when an utterance ENDS on them, signal the user is mid-thought
# (a pause to think, not a finished turn). Used by semantic endpointing to
# grant extended patience instead of cutting them off. Fillers, dangling
# conjunctions, prepositions, articles, and incomplete verb/pronoun phrases.
_CONTINUATION_WORDS = {
    # fillers
    "uh", "um", "umm", "uhh", "er", "erm", "hmm", "like", "well",
    # conjunctions
    "and", "but", "or", "so", "because", "cause", "cuz", "though", "although",
    "while", "since", "yet",
    # prepositions / articles / determiners
    "the", "a", "an", "to", "of", "for", "with", "without", "about", "at",
    "in", "on", "by", "from", "into", "onto", "this", "that", "these", "those",
    "my", "your", "his", "her", "their", "our", "its",
    # pronouns / aux verbs / incomplete phrases
    "i", "i'm", "im", "we", "you", "it", "is", "are", "was", "were", "be",
    "been", "have", "has", "had", "will", "would", "should", "could", "can",
    "do", "does", "did", "want", "need", "going", "gonna", "trying", "thinking",
    "if", "when", "what", "which", "who", "how", "than", "then",
}


def _looks_incomplete(text: str) -> bool:
    """True if the transcript looks like the user paused mid-thought rather
    than finishing. Heuristic: ends on a continuation word, OR ends on a
    comma, OR has no terminal punctuation and is very short."""
    t = (text or "").strip()
    if not t:
        return False  # nothing transcribed — let normal endpoint fire
    if t[-1] in ",":
        return True
    last_word = re.sub(r"[^\w']", "", t.split()[-1].lower())
    if last_word in _CONTINUATION_WORDS:
        return True
    return False


class StreamingPipelineEngine(DialogueEngine):
    def __init__(self, mic, stt: STTEngine, llm: LLMEngine,
                 tts: TTSEngine, memory: Memory, persona: str, sample_rate: int,
                 half_duplex: bool = True, agent=None):
        self.mic = mic
        self.stt = stt
        self.llm = llm
        self.tts = tts
        self.memory = memory
        self.persona = persona
        self.sr = sample_rate
        # A1.5: half_duplex=True suppresses mic during TTS to break the
        # AI-voice-loops-back feedback path. Re-enable spoken barge-in in A2
        # once we have echo cancellation.
        self.half_duplex = half_duplex
        # A3: gated tool execution (AgentLoop). None = plain conversation.
        self.agent = agent
        if agent is not None:
            # The confirm channel: destructive/sensitive actions get asked
            # out loud and proceed only on a spoken yes.
            agent.confirm = self._spoken_confirm

    def run(self) -> None:
        self.mic.start()
        mode = "half-duplex" if self.half_duplex else "barge-in"
        print(f"\n[ listening ({mode}) — speak naturally, Ctrl+C to quit ]\n")
        try:
            while True:
                self._one_turn()
        except KeyboardInterrupt:
            print("\n[ goodbye ]")
        finally:
            self.mic.stop()

    def _one_turn(self):
        text = self._listen_and_transcribe()
        if not text:
            return
        print(f"you> {text}")
        self.memory.append("user", text)

        # A2: compose context from recent flow + semantically-relevant past
        # instead of stuffing the whole history every turn.
        #   recent   : last N turns — short-term coherence
        #   relevant : top-K vector-similar past turns — long-term recall
        # Dedupe relevant against recent so we don't repeat the same line.
        recent = self.memory.recent_turns()
        relevant = self.memory.relevant_turns(text)
        recent_keys = {(r["role"], r["content"]) for r in recent}
        relevant = [r for r in relevant if (r["role"], r["content"]) not in recent_keys]

        system_content = self.persona

        # Durable facts about the user — ALWAYS in context (unlike recall,
        # which is query-dependent). This is what makes the AI consistently
        # know your name / work / preferences across every turn and session.
        facts = self.memory.facts_about("user") if hasattr(self.memory, "facts_about") else []
        if facts:
            facts_block = "\n\n## What you know about them:\n"
            for fct in facts:
                facts_block += f"- {fct['content']}\n"
            system_content += facts_block

        if relevant:
            # relevant_turns now returns only USER turns, so these are all
            # things they said in the past — never the AI's own lines (which
            # fed the parrot loop). Framed as notes, not a chat transcript.
            recall_block = "\n\n## Things they've mentioned before:\n"
            for r in relevant:
                recall_block += f"- \"{r['content']}\"\n"
            recall_block += (
                "\nWeave these in only if relevant. Don't recite them or say "
                "'I remember you said…' — just talk like someone who knows them."
            )
            system_content += recall_block

        messages = [{"role": "system", "content": system_content}] + recent

        barge = self.mic.user_speaking
        # Start the AI's turn from a clean mic state — drop the user's trailing
        # frames and reset the barge-in debounce so we don't carry noise over.
        self.mic.resume()
        if self.half_duplex:
            self.mic.suppress()           # fallback for laptop-speaker setups
        else:
            self.mic.tts_started()        # raise VAD threshold while AI talks

        try:
            full = self._run_rounds(messages, barge)
            # Backstop: small models sometimes ignore the persona's "no stage
            # directions" rule and reply with only `*silence*` — strips empty,
            # would have been silent. Re-prompt once with a corrective system
            # message and play THAT instead.
            if not _strip_unspeakable(_strip_tool_calls(full)).strip():
                print("[ retry: reply was empty ]")
                retry_messages = messages + [
                    {"role": "assistant", "content": full.strip() or "*silence*"},
                    {"role": "system", "content": (
                        "Your previous reply was empty — only a stage "
                        "direction or asterisks. That's not a reply. Now "
                        "answer in plain spoken words. No asterisks. No "
                        "descriptions of action or silence. Just say "
                        "something brief and human."
                    )},
                ]
                full_retry = self._generate_and_speak(
                    retry_messages, barge, label="ai*> "
                )
                full = (full + "\n" + full_retry).strip()
        finally:
            # Always reset: lifts any suppression, drops AI-voice echo, clears
            # debounce, and pops the mic out of TTS-active mode.
            self.mic.tts_stopped()
            self.mic.resume()

        # Store the *speakable* assistant text only — what the user actually
        # heard. Stage directions and tool-call machinery don't get persisted
        # into memory, so they can't come back as few-shot poison via recall.
        speakable = _strip_unspeakable(_strip_tool_calls(full)).strip()
        if speakable:
            self.memory.append("assistant", speakable)

    def _listen_and_transcribe(self) -> str:
        """Capture one user utterance and transcribe it.

        Streaming path (Parakeet & friends): STT runs WHILE the user is
        speaking, so when endpointing fires the transcript is already ready —
        STT-at-endpoint latency drops from ~300ms to ~50ms. Falls back to
        batch transcribe for non-streaming engines (faster-whisper).
        """
        if getattr(self.stt, "supports_streaming", False):
            self.stt.start_stream()
            # Semantic endpointing: when the normal silence window elapses,
            # peek at the partial transcript. If it ends mid-thought ("...uh",
            # "...and", "...have"), return False so the mic waits longer.
            self.mic.listen_utterance(
                on_frame=self.stt.add_frame,
                on_reset=lambda: (self.stt.end_stream(), self.stt.start_stream()),
                endpoint_check=lambda: not _looks_incomplete(self.stt.partial_text()),
            )
            return self.stt.end_stream()
        # Non-streaming fallback: collect then transcribe (no partial mid-stream,
        # so no semantic endpointing — just the fixed silence window).
        audio = self.mic.listen_utterance()
        return self.stt.transcribe(audio, self.sr)

    def _run_rounds(self, messages, barge) -> str:
        """Generate-with-tools loop (A3). Each round: stream a reply (spoken
        text plays as usual; <tool_call> blocks are silenced), then if the
        model requested tools, execute them through the gated AgentLoop and
        feed results back for another round. Bounded by agent.max_rounds so
        a confused model can't spin forever."""
        from .agent import parse_tool_calls

        tools = self.agent.llm_schemas() if self.agent else None
        spoken_all = []
        max_rounds = self.agent.max_rounds if self.agent else 1

        for _ in range(max_rounds):
            full = self._generate_and_speak(messages, barge,
                                            label="ai > ", tools=tools)
            spoken_all.append(_strip_tool_calls(full))
            calls = parse_tool_calls(full) if self.agent else []
            if not calls:
                break
            # Feed the model's own (raw) turn back, then each tool result.
            messages = messages + [{"role": "assistant", "content": full}]
            for c in calls:
                print(f"[ tool: {c['name']}({json.dumps(c['arguments'])[:120]}) ]")
                result = self.agent.execute(c["name"], c["arguments"])
                messages.append({
                    "role": "tool",
                    "name": c["name"],
                    "content": result,
                })
        return "\n".join(s for s in spoken_all if s).strip()

    def _spoken_confirm(self, prompt: str) -> bool:
        """Confirm-before-harm, voice-first: speak the question, listen for
        one utterance, accept only an explicit yes. Anything ambiguous is a
        no — fail closed."""
        print(f"[ confirm? ] {prompt}")
        artifact = self.tts.synth(prompt)
        if artifact is not None:
            self.tts.play_audio(artifact, threading.Event())
        # Reopen the mic for the answer (we're mid-AI-turn, so it's gated).
        self.mic.tts_stopped()
        self.mic.resume()
        try:
            answer = (self._listen_and_transcribe() or "").lower()
        finally:
            if self.half_duplex:
                self.mic.suppress()
            else:
                self.mic.tts_started()
        print(f"you> {answer}")
        yes = ("yes", "yeah", "yep", "sure", "go ahead", "do it", "confirm",
               "okay", "ok")
        no_words = ("no", "don't", "stop", "cancel", "nope", "never")
        if any(w in answer for w in no_words):
            return False
        return any(w in answer for w in yes)

    def _generate_and_speak(self, messages, barge, label: str = "ai > ",
                            tools=None) -> str:
        """Run one LLM stream → sentence split → synth → play through the
        three-thread pipeline. Returns the raw LLM output (pre-strip) so the
        caller can decide whether to retry on empty.

        Three-thread pipeline so first-audio-out is bounded by LLM-time only:
          main thread:   LLM stream → split sentences → push sentence_q
          synth worker:  sentence_q → strip → synth → push audio_q
          play worker:   audio_q → play_audio (blocks)
        MLX stays on main (per-thread Stream cache); synth (ONNX) and play
        (sounddevice) are thread-safe so they parallelise cleanly.
        """
        speak_start = time.time()
        sentence_q: "queue.Queue" = queue.Queue(maxsize=10)
        audio_q: "queue.Queue" = queue.Queue(maxsize=2)
        state = {"interrupted": False}

        def synth_worker():
            try:
                while True:
                    s = sentence_q.get()
                    if s is _PRODUCER_DONE:
                        break
                    if state["interrupted"]:
                        continue
                    spoken = _strip_unspeakable(s)
                    if not spoken:
                        continue
                    artifact = self.tts.synth(spoken)
                    if artifact is not None and not state["interrupted"]:
                        audio_q.put(artifact)
            finally:
                audio_q.put(_PRODUCER_DONE)

        def play_worker():
            while True:
                item = audio_q.get()
                if item is _PRODUCER_DONE:
                    return
                if state["interrupted"]:
                    continue
                self.tts.play_audio(item, barge)
                if not self.half_duplex and self._barged(barge, speak_start):
                    state["interrupted"] = True

        sw = threading.Thread(target=synth_worker, daemon=True)
        pw = threading.Thread(target=play_worker, daemon=True)
        sw.start()
        pw.start()

        full = ""
        buf = ""
        tool_mode = False  # once a <tool_call> starts, nothing more is spoken
        # Mid-stream abort: if the model produces a substantial run of
        # text that is ENTIRELY stage directions, kill the stream early
        # instead of letting it generate 50 lines of *silence*. Retry
        # handles producing the actual reply.
        STAGE_LOOP_THRESHOLD = 100  # ~20-30 tokens
        try:
            print(label, end="", flush=True)
            for piece in self.llm.stream(messages, tools=tools):
                if state["interrupted"]:
                    break
                full += piece
                buf += piece
                print(piece, end="", flush=True)
                # Tool calls are protocol, not speech. The model may say a
                # lead-in sentence first ("Let me check.") — that gets spoken;
                # from the moment the tag appears, the rest stays silent.
                if not tool_mode and "<tool_call>" in full:
                    tool_mode = True
                    buf = buf.split("<tool_call>")[0]
                    if buf.strip():
                        sentence_q.put(buf.strip())
                    buf = ""
                if tool_mode:
                    continue
                if (len(full) > STAGE_LOOP_THRESHOLD
                        and not _strip_unspeakable(full).strip()):
                    print(" [abort: stage-direction loop]", flush=True)
                    break
                sentences, buf = _flush_sentences(buf)
                for s in sentences:
                    if state["interrupted"]:
                        break
                    sentence_q.put(s)
            tail = buf.strip()
            if tail and not state["interrupted"] and not tool_mode:
                sentence_q.put(tail)
        finally:
            sentence_q.put(_PRODUCER_DONE)
            sw.join(timeout=60.0)
            # CRITICAL: block until playback actually finishes. The old 15s
            # cap returned mid-playback on long replies; the caller then
            # unmuted the mic while the AI was still talking, its own speech
            # came back as the next "user" turn, and it held a conversation
            # with itself. Generous cap only as a wedge-guard — and if we do
            # bail, kill the audio rather than unmute over it.
            pw.join(timeout=300.0)
            if pw.is_alive():
                try:
                    import sounddevice as _sd
                    _sd.stop()
                except Exception:
                    pass
                pw.join(timeout=5.0)
            print()
        return full

    @staticmethod
    def _barged(barge: threading.Event, speak_start: float) -> bool:
        # grace window so we don't trip on the user's trailing audio
        if time.time() - speak_start < 0.3:
            return False
        return barge.is_set()


class FullDuplexEngine(DialogueEngine):
    """Future: true concurrent listen+speak via a speech-to-speech model
    (NVIDIA PersonaPlex / Kyutai Moshi). Prefer a Thinker/Talker split so the
    LLM stays in text/hidden-state space and keeps tool-calling + memory.
    Implements DialogueEngine so it swaps in with zero changes upstream."""

    def __init__(self, *args, **kwargs):
        self._args = (args, kwargs)

    def run(self) -> None:
        raise NotImplementedError(
            "FullDuplexEngine is the Stage-A1.5+ upgrade. Wire a full-duplex "
            "S2S backend (PersonaPlex/Moshi) here once hardware allows."
        )

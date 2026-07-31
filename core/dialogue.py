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

# Chunk boundary regex. FULL sentences only (. ! ? before whitespace/end, or
# newline) — comma/colon flushing chopped prosody into robotic fragments
# ("Sure," as its own clip). Kokoro voices a whole sentence far more
# naturally, and with the prompt cache TTFT is low enough that we don't need
# sub-sentence latency hiding. "U.S." / "3.5" stay whole; never split hyphens.
# The lookbehind blocks splitting after dotted initialisms ("U.S. market"
# must not break after "U.S."): a period preceded by <dot><letter> is an
# abbreviation dot, not a sentence end.
_SENTENCE_END = re.compile(
    r"(.+?(?:(?<!\.[A-Za-z])[.!?]+(?=\s|$)|\n))", re.DOTALL)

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


_SPECIAL_MARKER = re.compile(r"<\|\w+\|>.*", re.DOTALL)


def _strip_unspeakable(text: str) -> str:
    """Strip stage-direction / markdown noise from a sentence before TTS.
    Links keep their label ([OECD Report](url) → OECD Report); raw URLs and
    list markers disappear entirely. Anything after a leaked special-token
    marker is runaway generation — drop it wholesale."""
    text = _SPECIAL_MARKER.sub("", text or "")
    text = _MD_LINK.sub(r"\1", text)
    text = _BARE_URL.sub("", text)
    text = _LIST_PREFIX.sub("", text)
    return _UNSPEAKABLE.sub("", text).strip(" :\n\t")


_TOOL_CALL_BLOCK = re.compile(r"<tool_call>.*?(?:</tool_call>|$)", re.DOTALL)
# Bare tool-call JSON (no tags — the parser executes these too) and the
# orphaned snake_case tool name left beside it must never be SPOKEN.
_BARE_CALL_TEXT = re.compile(
    r'(?:\b[a-z]+(?:_[a-z]+)+\s*)?'
    r'\{\s*"name"\s*:\s*"[\w\-.]+"\s*,\s*"arguments"\s*:\s*\{.*?\}\s*\}'
    r'|(?:\b[a-z]+(?:_[a-z]+)+\s*\{[^{}]*\})',
    re.DOTALL)

# "Mhm, let me look that up." …and then nothing. The model regularly promises
# an action and ends its turn without calling any tool. When a reply matches
# this and zero tools fired, the round loop injects one corrective nudge and
# lets it try again — mechanical follow-through, not trust.
_UNKEPT_PROMISE = re.compile(
    r"\b(?:let me|i'?ll|i will|gonna|going to|one (?:sec|moment))\s+"
    r"(?:\w+\s+){0,2}?(?:look|check|search|find|fetch|get|grab|save|write|pull)",
    re.IGNORECASE)

_PROMISE_NUDGE = (
    "You promised an action but called no tool. Your next reply must be "
    "ONLY the tool call — no prose, no summary, no apology. Emit the "
    "<tool_call> block now."
)

# The user asked for an action in so many words ("save a note...", "write
# that down"). If the whole turn ends with zero tool calls, that's a dropped
# request — same nudge applies even when the model never said "let me".
_USER_ACTION_REQUEST = re.compile(
    r"\b(save|write|jot|note (?:that|this|it)|create|make a (?:file|note)|"
    r"put (?:that|this|it) in|delete|remove|look up|search|find out|fetch|"
    # Device/media actions belong here too: without them "Sure." after
    # "want me to play something?" carried no pending request, the gate
    # stayed quiet, and she named a song she had never played.
    r"play|open|launch|start|put on|turn (?:it|the|up|down)|set the|"
    r"mute|unmute|pause|skip|resume)\b",
    re.IGNORECASE)

# A bare go-ahead ("go ahead", "yes please", "do it") carries the PREVIOUS
# turn's request. Without this the honesty gate saw only "Go ahead." — which
# asks for nothing — and let her announce that Spotify was open when she had
# never called a tool.
_AFFIRMATION = re.compile(
    r"^\s*(?:yes|yeah|yep|yup|sure|ok|okay|please|go ahead|go for it|do it|"
    r"sounds good|alright|right|now|that one|the first one)"
    r"[\s,.!]*(?:please|then|now)?[\s,.!]*$", re.IGNORECASE)


def _carries_prior_request(text: str, pending: bool) -> bool:
    """Does this turn still count as asking for an action?"""
    return bool(_USER_ACTION_REQUEST.search(text)) or \
        (pending and bool(_AFFIRMATION.match(text or "")))


_ACTION_NUDGE = (
    "The user asked you to perform an action and you haven't called any "
    "tool. Your next reply must be ONLY the tool call that does what they "
    "asked — no prose. Emit the <tool_call> block now."
)

# Fabricated success: zero tools ran but the reply claims the deed is done
# ("Saved it to your workspace!"). Money-grade dishonesty — mechanically
# overridden with the truth.
# Claims of having DONE something. Only consulted when an action was asked
# for and no tool ran, so breadth here is safe — and necessary: this list
# knew only about files, so "Spotify is open!" sailed straight through.
_ACTION_CLAIM = re.compile(
    r"\b(saved|created|wrote|written|added|noted|deleted|removed|sent|"
    r"opened|opening|launched|launching|started|starting|playing|played|"
    r"paused|skipped|muted|turned (?:it )?(?:up|down)|set (?:the |your )?"
    r"volume|is open|is now open|it'?s open|it'?s playing|"
    r"it'?s done|all set|here we go|done and dusted)\b", re.IGNORECASE)

_HONEST_FAIL = ("I tried to do that but it didn't go through on my end — "
                "mind asking me once more?")

# The date and time are already stated as FACT in the context block every
# turn, so a clock question is answered from grounding — searching the web for
# it produced a list of clock websites instead of the time. Excluded from the
# current-events nudge for that reason.
_CLOCK_QUERY = re.compile(
    r"\b(?:what(?:'s| is)?\s+(?:the\s+)?time|current time|time (?:is it|"
    r"right now|now)|what day is|today'?s date|what'?s the date)\b",
    re.IGNORECASE)


_SEARCH_NUDGE = (
    "That question is about current events and you answered without "
    "searching. Your next reply must be ONLY a web_search tool call. Do not "
    "answer from memory."
)

# Mid-task stalls: the model pauses a tool chain to ask permission or
# announce waiting ("Could you hold on?" / "Would you like me to fetch it?")
# — turning a one-turn task into three round-trips. Mechanically nudged to
# just finish.
_MID_TASK_STALL = re.compile(
    r"\b(?:would you like me to|do you want me to|should i|want me to)\s+"
    r"(?:fetch|get|check|look|search|find|pull|grab|start|continue)"
    r"|\b(?:hold on|bear with me|one (?:sec|second|moment)|"
    r"give me a (?:sec|second|moment|minute)|"
    r"let'?s (?:start|begin) with|one at a time|"
    r"shall (?:i|we) (?:start|continue|proceed))\b",
    re.IGNORECASE)

_CONTINUE_NUDGE = (
    "You are MID-TASK. Do not ask permission and do not announce waiting — "
    "the user already asked for this. Complete the task NOW: emit the tool "
    "call(s) you still need, then give only the final answer."
)

# Stock/share-price questions must go through the stock_price tool (live
# quotes) — web snippets gave stale, contradictory prices in live testing.
_STOCK_QUERY = re.compile(
    r"\b(stock|share)s?\b|\bticker\b|\btrading at\b|"
    r"\bshare price\b|\bmarket (?:price|cap)\b", re.IGNORECASE)

# "I wasn't asking about a stock", "that's enough about stocks", "forget the
# weather" — the topic word is present but the user is CLOSING the topic, not
# requesting it. Without this, keyword intent matching reads a refusal as a
# request and the guardrail loop nudges her to answer a question nobody asked.
_TOPIC_DECLINE = re.compile(
    # negation attached to asking/wanting: "I wasn't asking about stocks",
    # "I don't want the news". Contractions are matched on the "n't" tail
    # because there is no word boundary inside "don't".
    r"(?:\bnot\b|\bnever\b|n['\u2019]t\b)[^.?!]{0,30}"
    r"\b(?:ask\w*|want\w*|need\w*|mean\w*|care\w*|interested)\b|"
    # explicit close-the-topic phrasings
    r"\b(?:that'?s|thats|ok|okay)\s+enough\b|\benough\s+(?:about|of|with)\b|"
    r"\bforget (?:it|that|the|about)\b|\bnever ?mind\b|"
    r"\bstop (?:talking |going on )?about\b|\bdrop (?:it|that)\b|"
    r"\bmoving on\b|\bdone with\b|\bchange the subject\b",
    re.IGNORECASE)


def _wants_topic(pattern, text: str) -> bool:
    """Topic pattern matched AND the user isn't waving the topic off."""
    return bool(pattern.search(text)) and not _TOPIC_DECLINE.search(text)


_STOCK_NUDGE = (
    "This is a stock-price question. Your next reply must be ONLY a "
    "stock_price tool call (it accepts company names). Do not use "
    "web_search for prices."
)

# Deterministic quote path: stale prices from past conversations poison the
# context and the model parrots them ($145.30 forever). For price questions
# we don't rely on model discretion — code extracts the companies, calls the
# tool itself, injects LIVE results, and a post-check blocks any spoken
# number that didn't come from the tool.
# Company/ticker extraction. Handles the phrasings people actually use:
#   "stock price of X and Y" · "what's X trading at" · "how much is X stock"
#   "price of X shares" · "AAPL stock price" · "X stock"
_STOCK_ENTITY_PATTERNS = [
    re.compile(r"(?:stock|share)s?\s+(?:price|value|quote)s?\s+(?:of|for)\s+"
               r"(.+?)[?.!]*$", re.IGNORECASE),
    re.compile(r"\bprice\s+(?:of|for)\s+(.+?)(?:\s+(?:stock|share)s?)?[?.!]*$",
               re.IGNORECASE),
    re.compile(r"\bhow much (?:is|are)\s+(.+?)(?:\s+(?:stock|share)s?)?[?.!]*$",
               re.IGNORECASE),
    re.compile(r"\b(?:is|are|was)?\s*(.+?)\s+trading at\b", re.IGNORECASE),
    re.compile(r"^(.+?)\s+(?:stock|share)s?\b", re.IGNORECASE),
    re.compile(r"\b(?:stock|share)s?\s+(?:price\s+)?(?:of|for)?\s*(.+?)[?.!]*$",
               re.IGNORECASE),
]

# Filler that survives the patterns but isn't a company name.
_STOCK_STOPWORDS = re.compile(
    r"^(?:the|a|an|me|my|us|current|latest|today'?s?|right now|now|please|"
    r"what'?s?|whats|is|are|it|that|this|of|for|and|give|tell|get|check)$",
    re.IGNORECASE)


# Capitalised words that are never companies (sentence starters, pronouns).
_NOT_A_COMPANY = {
    "with", "i'm", "im", "i", "the", "a", "an", "and", "but", "so", "what",
    "whats", "what's", "how", "why", "when", "where", "who", "can", "could",
    "would", "should", "give", "get", "tell", "show", "check", "find", "look",
    "looking", "want", "need", "please", "hey", "hi", "hello", "myra", "ok",
    "okay", "yes", "no", "also", "just", "let", "lets", "let's", "there",
    "here", "that", "this", "these", "those", "it", "its", "it's", "we",
    "you", "they", "he", "she", "my", "your", "our", "for", "specific",
    "recent", "today", "now", "current", "latest", "stats", "info", "some",
    "which", "did", "do", "does", "was", "were", "is", "are", "about",
    "asking", "asked", "enough", "sorry", "actually", "nope", "nah",
}


def _clean_company(raw: str) -> str:
    """Reduce a captured phrase to a plausible company/ticker.

    Greedy phrase capture was resolving junk into real tickers ("I'm looking
    for specific" → Impinj). So we keep only ticker-shaped tokens or runs of
    Capitalised words, capped at 3 words — a company name, not a sentence."""
    raw = re.sub(r"\b(stock|share|shares|price|prices|quote|value|current|"
                 r"latest|recent|today'?s|now)\b", " ", raw or "",
                 flags=re.IGNORECASE)
    raw = raw.strip(" ,.?!'\"")
    if not raw:
        return ""
    # All-caps ticker anywhere in the fragment wins outright.
    tick = re.search(r"\b[A-Z]{1,5}(?:\.[A-Z])?\b", raw)
    words = raw.split()
    caps = []
    for w in words:
        bare = w.strip(",.?!'\"")
        if not bare:
            continue
        if bare.lower() in _NOT_A_COMPANY:
            if caps:
                break                  # end of the company run
            continue                   # skip leading filler
        if bare[0].isupper() or bare.isupper():
            caps.append(bare)
        elif caps:
            break                      # keep only the FIRST capitalised run
    if caps:
        return " ".join(caps[:3])
    if tick and len(words) <= 2:
        return tick.group(0)
    return ""


_STOCK_ENTITY = _STOCK_ENTITY_PATTERNS[0]     # kept for existing tests


# Note-saving is the most common action and the local model's tool-routing
# collapses as the tool list grows (19 tools now) — so, like prices/news/
# weather, CODE performs the obvious case and the model only phrases it.
_SAVE_NOTE = re.compile(
    r"\b(?:save|write|jot|make|create)\b[^.?!]*?\b(?:note|file)\b"
    r"[^.?!]*?\bcalled\s+(?P<name>[\w.\-]+)"
    r"[^.?!]*?\b(?:with|saying|that says|containing)\b\s*"
    r"(?:the\s+)?(?:text|content)?\s*:?\s*(?P<body>.+?)[.?!]*$",
    re.IGNORECASE)


# Style directives aimed at HER MANNER of speaking. Deliberately narrow: it
# must be an imperative about how she is/talks/acts, so "be careful with that
# file" or "be quick about it" don't rewrite her personality. Deterministic
# because the local model routes this to web_search instead of set_persona.
_PERSONA_DIRECTIVE = re.compile(
    r"^(?:from now on,?\s+|going forward,?\s+|please\s+)?"
    r"(?:can you |could you |i want you to |i'?d like you to |try to )?"
    r"(?:"
    r"(?:be|act|sound|talk|speak)\s+(?:more|less|like)\b"
    r"|(?:be|act|sound|talk|speak)\s+(?:much|a lot|way|far|a bit)\s+\w+"
    r"|stop\s+(?:being|acting|sounding|talking)\b"
    r"|don'?t\s+(?:be|act|sound|talk)\s+so\b"
    r"|(?:act|talk|speak)\s+like\s+(?:a|an|my)\b"
    r"|be\s+my\b"
    r")",
    re.IGNORECASE)


def _prefetch_persona(agent, user_text: str):
    """Apply an explicit 'be more X' style directive in code."""
    if agent is None or agent.registry.get("set_persona") is None:
        return None
    t = (user_text or "").strip()
    if not _PERSONA_DIRECTIVE.search(t):
        return None
    return agent.execute("set_persona", {"description": t.rstrip(".!?")})


def _prefetch_save_note(agent, user_text: str):
    """Handle an unambiguous 'save a note called X with the text Y' directly."""
    if agent is None or agent.registry.get("write_file") is None:
        return None
    m = _SAVE_NOTE.search(user_text.strip())
    if not m:
        return None
    name = m.group("name").strip()
    body = m.group("body").strip().strip('"\'')
    if not name or not body:
        return None
    return agent.execute("write_file", {"path": name, "content": body})


def _extract_companies(user_text: str) -> list:
    """Company names a price question actually names — the shared basis for
    'is there anything here to look up?'. Empty means nudging her to fetch a
    quote is pointless; she'd only be able to ask which stock, again."""
    raw = None
    for pat in _STOCK_ENTITY_PATTERNS:
        m = pat.search((user_text or "").strip())
        if m and _clean_company(m.group(1)):
            raw = m.group(1)
            break
    if raw is None:
        return []
    names = []
    for part in re.split(r"\band\b|,|&|\bplus\b", raw, flags=re.IGNORECASE):
        c = _clean_company(part)
        if 1 < len(c) < 50 and not _STOCK_STOPWORDS.match(c):
            names.append(c)
    return names[:4]


def _prefetch_stock_quotes(agent, user_text: str):
    """If this is a parseable price question, fetch quotes NOW (code, not
    model). Returns authoritative results text, or None."""
    if agent is None or not _wants_topic(_STOCK_QUERY, user_text):
        return None
    names = _extract_companies(user_text)
    if not names:
        return None
    lines = []
    for n in names:
        r = agent.execute("stock_price", {"symbol_or_company": n})
        lines.append(r.splitlines()[-1].strip())
    return "\n".join(lines)


_PRICE_TOKEN = re.compile(r"\d{1,6}\.\d{2}")

# News intent → deterministic prefetch of REAL headlines (web_search returns
# site descriptions — "CNN provides breaking news" — which the model then
# narrates as if it were news).
_NEWS_QUERY = re.compile(r"\b(news|headlines?)\b", re.IGNORECASE)


# Weather intent → same deterministic treatment (a guessed temperature is a
# hallucination the user can feel).
_WEATHER_QUERY = re.compile(
    r"\b(weather|temperature|forecast|how (?:hot|cold|warm)|"
    r"(?:is it|will it) (?:rain|snow))\b", re.IGNORECASE)
_WEATHER_PLACE = re.compile(
    r"\b(?:in|for|at)\s+([A-Z][\w.\- ]{1,40}?)"
    r"(?=\s*[?.!,]|\s+(?:today|tomorrow|now|tonight)\b|$)")


def _prefetch_weather(agent, user_text: str):
    """Weather questions get real numbers fetched by CODE before the model
    speaks — same rule as prices and headlines."""
    if agent is None or not _WEATHER_QUERY.search(user_text):
        return None
    if agent.registry.get("get_weather") is None:
        return None
    m = _WEATHER_PLACE.search(user_text)
    return agent.execute("get_weather",
                         {"place": m.group(1).strip() if m else ""})


def _prefetch_news(agent, user_text: str):
    if agent is None or not _NEWS_QUERY.search(user_text):
        return None
    if agent.registry.get("get_news") is None:
        return None
    # Use the user's own words as the topic (minus the ask-verbiage).
    topic = re.sub(r"^.*?(?:news|headlines?)\s*(?:from|about|on|in|of)?\s*",
                   "", user_text, flags=re.IGNORECASE).strip(" ?.!") or \
            "top stories US"
    result = agent.execute("get_news", {"topic": topic})
    # Relevance check. A news search for a story the index doesn't have still
    # returns SOMETHING — generic tech headlines — and she presented those as
    # the story he asked about. If nothing shares a real word with the topic,
    # say so instead of narrating whatever came back.
    stop = {"the", "and", "for", "that", "this", "with", "from", "about",
            "latest", "news", "headlines", "recent", "just", "was", "were",
            "been", "some", "any", "give", "tell", "days", "day", "ago"}
    want = {w for w in re.findall(r"[a-z]{3,}", topic.lower()) if w not in stop}
    if want and result and not result.lower().startswith("error"):
        have = set(re.findall(r"[a-z]{3,}", result.lower()))
        if not (want & have):
            return (result + "\n\nNOTE: none of these headlines actually "
                    f"mention '{topic}'. Tell them plainly that you could not "
                    "find that story, and do NOT describe these as being "
                    "about it. Offer to search again with different wording.")
    return result


def _price_check(spoken: str, authoritative: str):
    """True if every price-looking number in `spoken` appears in the
    authoritative tool output — the never-trust-the-model rule for money."""
    allowed = set(_PRICE_TOKEN.findall(authoritative or ""))
    return all(p in allowed for p in _PRICE_TOKEN.findall(spoken or ""))


def _strip_tool_calls(text: str) -> str:
    """Remove tool-call machinery from a reply — tagged blocks AND bare
    JSON calls — it's protocol, not speech, and must never reach TTS or
    conversational memory."""
    text = _TOOL_CALL_BLOCK.sub("", text or "")
    text = _BARE_CALL_TEXT.sub("", text)
    return text.strip()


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


# Queries about the present — the model must SEARCH, not answer from its
# stale training. "did X happen yesterday", "latest", "current price", etc.
_TEMPORAL_QUERY = re.compile(
    r"\b(today|yesterday|tomorrow|tonight|right now|currently|current|latest|"
    r"recent(?:ly)?|this (?:week|month|year|morning)|breaking|news|headline|"
    r"weather|price|stock|score|now|just (?:happened|announced|released)|"
    r"as of|up to date|these days)\b", re.IGNORECASE)


class ConversationState:
    """The shared 'brain state' for a session — used identically by the voice
    engine and the text harness, so a conversation bug is reproducible in
    text mode without ears.

    Messages are APPEND-ONLY: persona system message once, then per turn a
    transient context message (facts + recall for that utterance) and the
    user message; after generation, the assistant's raw output and any tool
    results. Nothing is ever rewritten — which is exactly what lets the LLM
    layer keep an incremental KV cache across turns instead of re-evaluating
    the whole prompt every time (the 3-4s latency fix).
    """

    def __init__(self, memory: Memory, persona: str, seed_recent_n: int = 6,
                 max_messages: int = 80):
        self.memory = memory
        self.persona = persona
        self.max_messages = max_messages
        self.messages: List[dict] = [{"role": "system", "content": persona}]
        # A4.5: emotional state — decays toward a warm baseline, nudges per
        # turn, shapes tone + voice.
        from .affect import AffectEngine
        self.affect = AffectEngine(memory)
        self.affect_now = self.affect.current()
        # Cross-session continuity WITHOUT mid-thread resumption: prior turns
        # used to be seeded as live messages, so MYRA opened by continuing the
        # old conversation. Now the last thread is a BACKGROUND note — every
        # session starts fresh; she may briefly OFFER to pick it up, and
        # vector recall fetches older context on demand.
        # USER turns only: echoing MYRA's own old lines back (incl. stale
        # prices, offers) made her hallucinate continuations in greetings.
        tail = [t for t in memory.recent_turns(seed_recent_n * 2)
                if t["role"] == "user"][-seed_recent_n:]
        if tail:
            lines = "\n".join(
                f"- they said: \"{t['content'][:140]}\"" for t in tail[-4:])
            self.messages.append({"role": "system", "content": (
                "## Where the LAST conversation left off (background only):\n"
                + lines +
                "\n\nThis is a NEW conversation — do NOT continue the old "
                "thread unprompted. Greet fresh. At most, offer once, in one "
                "short clause, to pick it back up if it feels unfinished."
            )})

    def begin_turn(self, user_text: str) -> List[dict]:
        """Append this turn's context + user message; return the full list."""
        self.memory.append("user", user_text)
        # Nudge mood from this turn, then build context with the new mood.
        self.affect_now = self.affect.update(user_text)
        context = self._context_block(user_text)
        if context:
            self.messages.append({"role": "system", "content": context})
        self.messages.append({"role": "user", "content": user_text})
        return self.messages

    def add_assistant(self, raw: str):
        if raw and raw.strip():
            self.messages.append({"role": "assistant", "content": raw})

    def add_tool_result(self, name: str, result: str):
        self.messages.append({"role": "tool", "name": name, "content": result})

    def add_system(self, content: str):
        self.messages.append({"role": "system", "content": content})

    def end_turn(self, spoken_text: str):
        """Persist what the user actually heard; compact if the session has
        grown past the cap (compaction resets the LLM cache upstream)."""
        if spoken_text:
            self.memory.append("assistant", spoken_text)

    def needs_compaction(self) -> bool:
        return len(self.messages) > self.max_messages

    def compact(self):
        """Keep persona + the most recent stretch. Caller must reset the LLM
        prompt cache afterwards — the prefix changes."""
        tail = [m for m in self.messages[1:] if m["role"] in ("user", "assistant")]
        self.messages = [{"role": "system", "content": self.persona}] + tail[-20:]

    def _context_block(self, user_text: str) -> str:
        parts = []
        # Ground her in NOW — the base model's training ends earlier, so
        # without this she treats the current year as "the future."
        parts.append(
            "FACT — today's date: " + time.strftime("%A, %B %d, %Y")
            + ", " + time.strftime("%I:%M %p")
            + ". The current year is " + time.strftime("%Y")
            + ". It is the PRESENT (your training data is older — trust "
            "this date, and never describe " + time.strftime("%Y")
            + " or earlier as 'the future').")
        # Current mood — colours the whole reply.
        parts.append(self.affect.describe(self.affect_now))
        facts = (self.memory.facts_about("")
                 if hasattr(self.memory, "facts_about") else [])
        if facts:
            user_facts = [f for f in facts if f["subject"].startswith("user")]
            my_name = next((f["content"] for f in facts
                            if f["subject"] == "companion.name"), None)
            if my_name:
                parts.append(f"Your name is {my_name} — they gave it to you.")
            if user_facts:
                parts.append("## What you know about them:\n" +
                             "\n".join(f"- {f['content']}" for f in user_facts))
        session_user = {m["content"] for m in self.messages if m["role"] == "user"}
        relevant = [r for r in self.memory.relevant_turns(user_text)
                    if r["content"] not in session_user
                    and r["content"] != user_text]
        if relevant:
            parts.append(
                "## Things they've mentioned before:\n" +
                "\n".join(f'- "{r["content"]}"' for r in relevant) +
                "\nWeave these in only if relevant. Don't recite them or say "
                "'I remember you said…' — just talk like someone who knows them."
            )
        if _TEMPORAL_QUERY.search(user_text):
            parts.append(
                "This question is about current/recent events. Your training "
                "is stale — you MUST call web_search and answer from the "
                "results. Do NOT answer from memory or claim something hasn't "
                "happened; if unsure whether something is recent, search."
            )
        return "\n\n".join(parts)


def _norm_words(s: str) -> set:
    return {w for w in re.findall(r"[a-z']{2,}", (s or "").lower())}


def _echo_overlap(heard: str, spoken: str) -> float:
    """Fraction of the heard words that appear in something she just said."""
    h = _norm_words(heard)
    if not h:
        return 0.0
    return len(h & _norm_words(spoken)) / len(h)


def _call_key(call) -> str:
    import json as _json
    try:
        args = _json.dumps(call.get("arguments") or {}, sort_keys=True)
    except Exception:
        args = str(call.get("arguments"))
    return str(call.get("name")) + "::" + args


def _stale_repeat(call, user_text: str) -> bool:
    """Is this tool call left over from an EARLIER turn rather than this one?

    Told "you asked for an action but called nothing", a small model will
    often COPY the most recent tool_call it can see in the transcript instead
    of composing a new one. That is how a request to play music re-ran a
    web_search for "current time right now" — and it is the "she keeps
    repeating herself" bug we have been chasing for days.

    The test: do any of the call's own argument words appear in what the user
    just said? If none do, the call has nothing to do with this turn. Cheap,
    and it cannot misfire on a genuine repeat (asking the time twice really
    does share the words).
    """
    vals = [v for v in (call.get("arguments") or {}).values()
            if isinstance(v, str)]
    if not vals:
        return False              # no-arg calls carry no evidence either way
    stop = {"the", "and", "for", "with", "what", "right", "now", "current",
            "please", "you", "your", "this", "that", "some", "any"}
    arg_words = {w for w in re.findall(r"[a-z]{3,}", " ".join(vals).lower())
                 if w not in stop}
    if not arg_words:
        return False
    said = set(re.findall(r"[a-z]{3,}", (user_text or "").lower()))
    return not (arg_words & said)


# Roughly the fastest anyone speaks, with headroom. Whisper answers noise by
# looping a phrase forever — your log had 1330 characters transcribed from a
# 1.0-second clip, which is physically impossible and cost a wake check, a
# log line, and a chance to false-trigger.
_MAX_CHARS_PER_SECOND = 28


def _looks_hallucinated(text: str, seconds: float) -> str:
    """Empty string if the transcript is plausible, else why it isn't."""
    t = (text or "").strip()
    if not t or seconds <= 0:
        return ""
    if len(t) > _MAX_CHARS_PER_SECOND * seconds + 40:
        return (f"{len(t)} chars from {seconds:.1f}s — nobody speaks that "
                "fast")
    # A phrase repeated over and over is the other signature: real speech
    # almost never repeats one short word past a handful of times.
    words = re.findall(r"[a-z']+", t.lower())
    if len(words) >= 8:
        top = max(set(words), key=words.count)
        if words.count(top) / len(words) > 0.5:
            return f"the word {top!r} is {words.count(top)}/{len(words)} of it"
    return ""


class _DeterministicCommands:
    """Shared zero-token path. Both the voice engines and the scriptable text
    engine mix this in, so an obvious command behaves identically whether it
    was spoken or typed."""

    def _remember_spoken(self, text: str) -> None:
        """Keep what she just said so we can recognise it coming back in
        through the mic."""
        if not text or not text.strip():
            return
        buf = getattr(self, "_spoken_recent", None)
        if buf is None:
            import collections
            buf = self._spoken_recent = collections.deque(maxlen=6)
        buf.append((time.time(), text.strip()))

    def _is_self_echo(self, heard: str) -> bool:
        """True if this 'user turn' is really her own voice bleeding back in.

        AEC and the VAD gate are analog defences and they leak — when they do,
        she transcribes herself, answers herself, and the conversation runs
        away (exactly what a too-sensitive barge-in threshold caused). This is
        the deterministic backstop: her own sentences are known text, so an
        utterance made almost entirely of words she just spoke is echo, not
        the user. A genuine reply reusing a word or two stays well under the
        threshold.
        """
        buf = getattr(self, "_spoken_recent", None)
        if not buf or not heard:
            return False
        # Only sentences she spoke JUST now can be bleeding back in. Past
        # this window it is the user, even if they echo her phrasing — which
        # they legitimately do ("switch to a different song" right after she
        # offers to).
        window = getattr(self, "_echo_window_s", 6.0)
        recent = [t for ts, t in buf if time.time() - ts <= window]
        if not recent:
            return False
        words = _norm_words(heard)
        if len(words) < 3:
            return False       # too short to judge; let it through
        # Echo is her own sentence coming back, so it is near-VERBATIM. A
        # contiguous run of her words is conclusive; bag-of-words overlap
        # alone is not, because a real command ("open Spotify and play
        # music") legitimately reuses most of the words she just said.
        hw = re.findall(r"[a-z']+", heard.lower())
        for said in recent:
            said_seq = " ".join(re.findall(r"[a-z']+", said.lower()))
            # STT garbles the tail of an echo ("something upbeat" came back
            # as "something up the end of the phone"), so requiring the WHOLE
            # utterance to be a substring misses real echo. A long contiguous
            # run of her words is the signal — echo starts verbatim and
            # degrades.
            run = getattr(self, "_echo_min_run_words", 4)
            for i in range(0, max(0, len(hw) - run + 1)):
                if " ".join(hw[i:i + run]) in said_seq:
                    return True
            if _echo_overlap(heard, said) >= getattr(
                    self, "_echo_overlap_threshold", 0.9):
                return True
        return False

    def _rest_state(self) -> str:
        """What the ring should show between turns: `asleep` once the wake
        session has lapsed, otherwise `idle`. Without this the ring stayed lit
        after a conversation ended and never told you she'd gone back to
        resting."""
        gate = getattr(self, "wake", None)
        if gate is not None and gate.enabled and not gate.awake:
            return "asleep"
        return "idle"

    def _try_command(self, text: str):
        """Deterministic path: obvious commands run with no model at all.

        Returns the spoken reply if handled, else None. The turn is still
        recorded in the transcript so she remembers doing it — she just
        didn't need a language model to do it.
        """
        router = getattr(self, "commands", None)
        if router is None:
            return None
        try:
            reply = router.handle(text)
        except Exception as e:
            print(f"[ commands: {e} — falling through to the model ]")
            return None
        if not reply:
            return None
        self.state.begin_turn(text)
        self.state.add_assistant(reply)
        self.memory.append("assistant", reply)
        return reply


class StreamingPipelineEngine(_DeterministicCommands, DialogueEngine):
    def __init__(self, mic, stt: STTEngine, llm: LLMEngine,
                 tts: TTSEngine, memory: Memory, persona: str, sample_rate: int,
                 half_duplex: bool = True, agent=None, sink=None,
                 silence_checkin_s: float = 25.0):
        self.mic = mic
        self.stt = stt
        self.llm = llm
        self.tts = tts
        self.memory = memory
        self.persona = persona
        self.sr = sample_rate
        # UI event sink (Stage A5). NullSink = headless/voice-only.
        from .bridge import NullSink
        self.sink = sink or NullSink()
        self._pending_say = None      # typed UI turn awaiting handling
        # Silence understanding: after this many seconds of mid-conversation
        # quiet, MYRA decides (from context) whether to check in softly or
        # give space. 0/None disables. Backoff doubles so she never nags.
        self.silence_checkin_s = silence_checkin_s or None
        self._silence_backoff = 1.0
        self._user_turns = 0
        self._quiet_accum = 0.0
        # A1.5: half_duplex=True suppresses mic during TTS to break the
        # AI-voice-loops-back feedback path. Re-enable spoken barge-in in A2
        # once we have echo cancellation.
        self.half_duplex = half_duplex
        # A3: gated tool execution (AgentLoop). None = plain conversation.
        self.agent = agent
        self.commands = None      # set by the factory (zero-token path)
        if agent is not None:
            # The confirm channel: destructive/sensitive actions get asked
            # out loud and proceed only on a spoken yes.
            agent.confirm = self._spoken_confirm
        # The session brain — shared with TextPipelineEngine so conversation
        # bugs reproduce in text mode. Append-only for prompt caching.
        self.state = ConversationState(memory, persona)

    def run(self) -> None:
        self.mic.start()
        mode = "half-duplex" if self.half_duplex else "barge-in"
        print(f"\n[ listening ({mode}) — speak naturally, Ctrl+C to quit ]\n")
        gate = getattr(self, "wake", None)
        if gate is not None and gate.enabled:
            # Asleep means asleep. As a login service she boots whenever the
            # Mac does, and greeting then is both startling and a lie about
            # her state — she isn't listening yet. Show the resting ring and
            # wait for the phrase.
            print(f"[ asleep — say {gate.phrase!r} to wake her ]")
            self.sink.emit({"type": "state", "value": "asleep"})
        else:
            self._greet()
        try:
            while True:
                # Service the ring's window events. No-op unless the overlay
                # is on; must happen on this (main) thread because AppKit is
                # not thread-safe.
                if hasattr(self.sink, "pump"):
                    self.sink.pump()
                self._one_turn()
        except KeyboardInterrupt:
            print("\n[ goodbye ]")
        finally:
            self.mic.stop()
            if hasattr(self.sink, "stop"):
                self.sink.stop()      # takes the ring down with her

    def _greet(self):
        """Speak a brief warm hello on launch (the app opens and Myra greets).
        Generated for personality, with a safe fallback."""
        try:
            # Ground the greeting in FACTS — without this she invented a
            # different name every session ("Hey, Jake!").
            facts = (self.memory.facts_about("")
                     if hasattr(self.memory, "facts_about") else [])
            user_name = next((f["content"] for f in facts
                              if f["subject"] == "user.name"), None)
            name_line = (f"Their name is {user_name} — use it. "
                         if user_name else
                         "You do NOT know their name yet — greet warmly "
                         "WITHOUT inventing one. ")
            self.state.add_system(
                "Open a BRAND-NEW conversation in one or two short spoken "
                "sentences. " + name_line +
                "Then ask what's on their mind. If the background shows the "
                "last thread felt unfinished, you may add ONE short clause "
                "offering to pick it back up — otherwise don't mention it. "
                "Never dive back into old topics as if no time passed.")
            self.sink.emit({"type": "state", "value": "speaking"})
            # Gate the mic during the greeting exactly like a normal turn, so
            # MYRA's own voice/echo doesn't poison the first real listen.
            if self.half_duplex:
                self.mic.suppress()
            else:
                self.mic.tts_started()
            try:
                # SAME tool schemas as every other turn — rendering the greet
                # without tools changed the prompt PREFIX and thrashed the KV
                # cache (full ~10s re-eval on the first real turn).
                full = self._generate_and_speak(
                    self.state.messages, threading.Event(), label="myra> ",
                    tools=self.agent.llm_schemas() if self.agent else None)
            finally:
                self.mic.tts_stopped()
                self.mic.resume()
            spoken = _strip_unspeakable(_strip_tool_calls(full)).strip()
            if spoken:
                self.state.add_assistant(full)
                self.sink.emit({"type": "ai", "text": spoken})
        except Exception as e:
            print(f"[ greet skipped: {e} ]")
        finally:
            self.sink.emit({"type": "state", "value": self._rest_state()})

    def _silence_turn(self):
        """The user went quiet mid-conversation. Let MYRA read the moment:
        soft check-in, pick the thread back up, or deliberately give space.
        Generated TEXT-FIRST so the stay-silent choice never reaches the
        speakers; backoff doubles each quiet round so she never nags."""
        waited = int((self.silence_checkin_s or 0) * self._silence_backoff)
        last_user = next((m["content"] for m in reversed(self.state.messages)
                          if m["role"] == "user"), "")
        print(f"[ silence: {waited}s — deciding how to respond ]", flush=True)
        self.state.add_system(
            f"The user has said nothing for about {waited} seconds. Their "
            f"last words were: \"{last_user[:120]}\". Read the moment from "
            "context and your mood: a gentle one-line check-in ('still "
            "there?' / 'take your time'), softly picking the thread back up, "
            "or — if silence feels right (they're working, thinking, or "
            "wanted space) — reply with exactly [stay-silent] and nothing "
            "else. Never guilt them for being quiet.")
        # Same tool schemas as normal turns — a tools-less render changes the
        # prompt prefix and resets the KV cache (seen live as '[ cache reset ]'
        # + seconds of re-eval right after every silence turn).
        full = "".join(self.llm.stream(
            self.state.messages,
            tools=self.agent.llm_schemas() if self.agent else None)).strip()
        self.state.add_assistant(full)
        spoken = _strip_unspeakable(_strip_tool_calls(full)).strip()
        self._silence_backoff = min(self._silence_backoff * 2, 8.0)
        if not spoken or "stay-silent" in full.lower():
            print("[ silence: chose to give space ]", flush=True)
            self.state.end_turn("")
            return
        print(f"myra> {spoken}", flush=True)
        self.sink.emit({"type": "state", "value": "speaking"})
        if self.half_duplex:
            self.mic.suppress()
        else:
            self.mic.tts_started()
        try:
            sentences, rem = _flush_sentences(spoken + " ")
            for s in (sentences or [spoken]):
                self.tts.speak(s, self.mic.user_speaking)
        finally:
            self.mic.tts_stopped()
            self.mic.resume()
        self.sink.emit({"type": "ai", "text": spoken})
        self.sink.emit({"type": "state", "value": self._rest_state()})
        self.state.end_turn(spoken)

    def _tick_jobs(self):
        """Advance ONE round of background work. Called only from idle waits
        (never before listening) — see core/jobs.py scheduling."""
        jobs = getattr(self.agent, "jobs", None) if self.agent else None
        if jobs is None:
            return
        try:
            jobs.tick(self.llm)
        except Exception as e:
            print(f"[ jobs: tick failed: {e} ]")
        self._drain_job_news()

    def _drain_job_news(self):
        """Surface finished deliverables (cheap — no LLM work)."""
        jobs = getattr(self.agent, "jobs", None) if self.agent else None
        if jobs is None:
            return
        for note in jobs.pop_announcements():
            print(f"[ job done: {note[:70]} ]")
            # Finishing work lifts her mood (A4.5 event-driven affect).
            try:
                self.state.affect_now = self.state.affect.event("job_done")
            except Exception:
                pass
            self.sink.emit({"type": "notice", "text": note})
            self.state.add_system(
                "Background update to share naturally in your NEXT reply "
                f"(one short sentence): {note}")

    def _one_turn(self):
        # NOTE: jobs are ticked only during IDLE waits (below), never here —
        # a pre-listen tick made the user wait a full LLM round before MYRA
        # would even hear them.
        self._drain_job_news()
        print("[ turn: listening… ]", flush=True)
        self.sink.emit({"type": "state", "value": "listening"})
        # A typed turn from the UI preempts the mic (keyboard fallback). The
        # mic wait aborts when one is pending; we then pop it here.
        self._pending_say = None
        text = self._listen_and_transcribe()
        if self._pending_say:
            text = self._pending_say.strip()
            self._pending_say = None
        if not text:
            if getattr(self.mic, "last_wait_timed_out", False):
                # Accumulate quiet time; the silence check-in fires only when
                # the full configured window has actually elapsed (short
                # job-grinding waits don't count as 'ignored her').
                waited = getattr(self.mic, "last_wait_s", 0.0)
                self._quiet_accum += waited
                self._tick_jobs()          # idle time = job time
                due = (self.silence_checkin_s or 0) * self._silence_backoff
                if self.silence_checkin_s and self._user_turns > 0 \
                        and self._quiet_accum >= due:
                    self._quiet_accum = 0.0
                    self._silence_turn()
                return
            # Surface misses so the testing transcript shows whether MYRA is
            # mis-hearing / hearing echo vs genuinely idle.
            gate = getattr(self, "wake", None)
            if gate is not None and gate.enabled and getattr(
                    gate, "explain", False):
                print("[ wake: nothing transcribable in that audio ]")
            self.sink.emit({"type": "notice", "text": "(didn't catch that)"})
            self.sink.emit({"type": "state", "value": self._rest_state()})
            return
        # WAKE GATE — before anything is printed, stored, or sent. While
        # asleep an overheard sentence is dropped here: it never becomes a
        # transcript on disk, never reaches a model, never costs a token.
        gate = getattr(self, "wake", None)
        if gate is not None and gate.enabled and not gate.awake:
            # Tell the UI she's alive but sleeping — "is she running?" must be
            # answerable without saying the wake word.
            self.sink.emit({"type": "state", "value": "asleep"})
        if gate is not None and gate.enabled:
            raw_audio = getattr(self.mic, "last_utterance", None)
            if not gate.allow(text, raw_audio, self.sr):
                self.sink.emit({"type": "state", "value": "asleep"})
                return
            text = gate.strip_phrase(text)
            if not text.strip():
                # Just her name — acknowledge rather than answering nothing.
                self._speak("Yeah?")
                self.sink.emit({"type": "state", "value": "listening"})
                return

        if self._is_self_echo(text):
            print(f"[ ignored own voice: {text[:60]!r} ]")
            self.sink.emit({"type": "state", "value": "listening"})
            return
        if gate is not None and gate.enabled:
            gate.keep_awake()
        self._user_turns += 1
        self._silence_backoff = 1.0     # they spoke — reset the patience curve
        self._quiet_accum = 0.0
        print(f"you> {text}")
        self.sink.emit({"type": "user", "text": text})
        self.sink.emit({"type": "state", "value": "thinking"})

        # Zero-token path first: an obvious command runs here and never
        # reaches a model. Speaks the tool's real result, so she cannot
        # narrate an action that didn't happen.
        done = self._try_command(text)
        if done is not None:
            print(f"ai > {done}")
            self.sink.emit({"type": "assistant", "text": done})
            self._speak(done)
            self.sink.emit({"type": "state", "value": "listening"})
            return

        # Session brain: appends context (facts + recall) + the user message.
        # Compaction (rare) changes the prefix, so the LLM cache must reset.
        if self.state.needs_compaction():
            self.state.compact()
            if hasattr(self.llm, "reset_cache"):
                self.llm.reset_cache()
        self.state.begin_turn(text)

        barge = self.mic.user_speaking
        # Start the AI's turn from a clean mic state — drop the user's trailing
        # frames and reset the barge-in debounce so we don't carry noise over.
        self.mic.resume()
        if self.half_duplex:
            self.mic.suppress()           # fallback for laptop-speaker setups
        else:
            self.mic.tts_started()        # raise VAD threshold while AI talks

        try:
            full = self._run_rounds(barge)
            # Backstop: small models sometimes ignore the persona's "no stage
            # directions" rule and reply with only `*silence*` — strips empty,
            # would have been silent. Re-prompt once with a corrective system
            # message and play THAT instead.
            if not _strip_unspeakable(_strip_tool_calls(full)).strip():
                print("[ retry: reply was empty ]")
                self.state.add_system(
                    "Your previous reply was empty — only a stage direction "
                    "or asterisks. That's not a reply. Now answer in plain "
                    "spoken words. No asterisks. No descriptions of action "
                    "or silence. Just say something brief and human."
                )
                full_retry = self._generate_and_speak(
                    self.state.messages, barge, label="ai*> ",
                    tools=self.agent.llm_schemas() if self.agent else None,
                )
                self.state.add_assistant(full_retry)
                full = (full + "\n" + full_retry).strip()
        finally:
            interrupted = getattr(self, "_turn_interrupted", False)
            # Reset the mic — but after a barge-in KEEP the buffered frames:
            # they hold the words the user already said while interrupting.
            self.mic.tts_stopped()
            self.mic.resume(preserve_frames=interrupted)

        # Persist ONLY what the user actually heard. On interruption that's
        # the sentences that finished playing — not the model's full text.
        if interrupted:
            spoken = " ".join(getattr(self, "_turn_played", [])).strip()
            print("[ interrupted — persisting only spoken part ]")
        else:
            spoken = _strip_unspeakable(_strip_tool_calls(full)).strip()
        self.sink.emit({"type": "ai", "text": spoken})
        self.sink.emit({"type": "state", "value": self._rest_state()})
        self.state.end_turn(spoken)

    def _pump_ui(self):
        """Service the ring's window events. Called per audio frame (~30ms)
        so state changes render while she's listening, not only between
        turns."""
        pump = getattr(self.sink, "pump", None)
        if pump is not None:
            pump()

    def _wake_stt(self):
        """A small, fast STT used ONLY while she's asleep.

        Every utterance in the room gets transcribed while asleep, just to see
        whether it was the wake phrase. Doing that with whisper-large costs
        1.4-2.1s per utterance, which is the whole "she takes ages to wake up"
        complaint — the delay is the detector, not the wake logic.

        A tiny model runs the same check in ~0.05s. Accuracy barely matters
        here: we only need enough to fuzzy-match two words, and the ACCURATE
        model takes over the moment she's awake. Same principle as the rest of
        the stack — cheap detector, expensive brain, and only when earned.
        """
        gate = getattr(self, "wake", None)
        if gate is None or not gate.enabled or gate.awake:
            return None
        if getattr(self, "_fast_stt", "unset") == "unset":
            self._fast_stt = None
            name = self._cfg_wake_fast_stt()
            if name:
                try:
                    from .factory import STT_REGISTRY, _pick
                    self._fast_stt = _pick(STT_REGISTRY, name, "STT")(
                        self._wake_stt_cfg())
                    print(f"[ wake: listening with {name} "
                          "(fast); the accurate model takes over once awake ]")
                except Exception as e:
                    print(f"[ wake: fast STT unavailable ({e}) — "
                          "using the main model ]")
        return self._fast_stt

    def _cfg_wake_fast_stt(self):
        cfg = getattr(self, "_cfg", None)
        return cfg.get("wake", "fast_stt", default=None) if cfg else None

    def _wake_stt_cfg(self):
        """A DEEP COPY of the config pointed at the small model.

        Mutating the shared config here would permanently switch her main STT
        to the tiny model — the fast one is for detecting two words, not for
        understanding her conversation.
        """
        import copy
        from .config import Config
        cfg = Config(copy.deepcopy(self._cfg._d))
        cfg.set("stt", "engine", value=self._cfg.get("wake", "fast_stt"))
        cfg.set("stt", "faster_whisper", "model",
                value=self._cfg.get("wake", "fast_stt_model",
                                    default="tiny.en"))
        # RECALL over precision. The main engine drops marginal audio to avoid
        # hallucinating; a wake detector that drops marginal audio simply never
        # wakes — which is exactly what happened: every utterance came back
        # empty. A spurious transcript here is harmless, because the fuzzy
        # phrase matcher won't match it.
        cfg.set("stt", "faster_whisper", "vad_filter", value=False)
        cfg.set("stt", "faster_whisper", "no_speech_threshold", value=0.95)
        cfg.set("stt", "faster_whisper", "min_seconds", value=0.25)
        return cfg

    def _listen_and_transcribe(self) -> str:
        """Capture one user utterance and transcribe it.

        Streaming path (Parakeet & friends): STT runs WHILE the user is
        speaking, so when endpointing fires the transcript is already ready —
        STT-at-endpoint latency drops from ~300ms to ~50ms. Falls back to
        batch transcribe for non-streaming engines (faster-whisper).
        """
        # Wait at most this long for speech to start; a timeout hands control
        # to the silence-understanding turn (only armed mid-conversation).
        max_wait = None
        if self.silence_checkin_s and self._user_turns > 0:
            max_wait = (self.silence_checkin_s * self._silence_backoff
                        - self._quiet_accum)
        # Background jobs pending → spin the loop every few seconds so idle
        # time grinds work (the silence check-in still fires on schedule via
        # the accumulated-quiet clock).
        jobs = getattr(self.agent, "jobs", None) if self.agent else None
        if jobs is not None and any(
                j.status in ("queued", "running") for j in jobs.jobs.values()):
            max_wait = 6.0 if max_wait is None else max(1.0, min(max_wait, 6.0))

        if getattr(self.stt, "supports_streaming", False):
            self.stt.start_stream()
            # Semantic endpointing: when the normal silence window elapses,
            # peek at the partial transcript. If it ends mid-thought ("...uh",
            # "...and", "...have"), return False so the mic waits longer.
            self.mic.listen_utterance(
                on_frame=self.stt.add_frame,
                on_reset=lambda: (self.stt.end_stream(), self.stt.start_stream()),
                endpoint_check=lambda: not _looks_incomplete(self.stt.partial_text()),
                abort_check=self._poll_typed_input,
                on_tick=self._pump_ui,
                max_wait_s=max_wait,
            )
            text = self.stt.end_stream()
            if not getattr(self.mic, "last_wait_timed_out", False):
                print(f"[ heard ({len(text)} chars): {text[:60]!r} ]", flush=True)
            return text
        # Non-streaming fallback: collect then transcribe (no partial mid-stream,
        # so no semantic endpointing — just the fixed silence window).
        audio = self.mic.listen_utterance(abort_check=self._poll_typed_input,
                                          on_tick=self._pump_ui,
                                          max_wait_s=max_wait)
        if self._pending_say is not None or not len(audio):
            return ""
        secs = len(audio) / float(self.sr)
        fast = self._wake_stt()
        if fast is not None:
            text = fast.transcribe(audio, self.sr)
            # If the cheap model heard nothing in a clip long enough to be a
            # real phrase, don't take its word for it — the whole feature
            # fails closed otherwise. Blips stay cheap; only substantial
            # audio pays for a second look.
            if not text.strip() and len(audio) / float(self.sr) >= 0.6:
                text = self.stt.transcribe(audio, self.sr)
                if text.strip():
                    print("[ wake: fast STT missed it; the main model "
                          f"heard {text[:40]!r} ]")
        else:
            text = self.stt.transcribe(audio, self.sr)
        bogus = _looks_hallucinated(text, secs)
        if bogus:
            print(f"[ discarded hallucinated transcript: {bogus} ]")
            text = ""
        print(f"[ heard {secs:.1f}s → ({len(text)} chars): {text[:60]!r} ]", flush=True)
        return text

    def _poll_typed_input(self) -> bool:
        """True if a UI 'say' command is waiting — aborts the mic wait so a
        typed turn is handled instead. The text is stashed for _one_turn."""
        cmd = self.sink.next_command(timeout=0)
        if cmd and cmd.get("cmd") == "say" and cmd.get("text"):
            self._pending_say = cmd["text"]
            return True
        return False

    def _run_rounds(self, barge) -> str:
        """Generate-with-tools loop (A3). Each round: stream a reply (spoken
        text plays as usual; <tool_call> blocks are silenced), then if the
        model requested tools, execute them through the gated AgentLoop and
        feed results back for another round. Bounded by agent.max_rounds so
        a confused model can't spin forever. All messages append to the
        session state so the LLM prompt cache stays valid."""
        from .agent import parse_tool_calls

        tools = self.agent.llm_schemas() if self.agent else None
        spoken_all = []
        max_rounds = self.agent.max_rounds if self.agent else 1

        nudged = 0
        round_temp = None
        any_calls = False
        self._round_tools = []
        self._turn_played = []
        self._turn_interrupted = False
        user_text = next((m["content"] for m in reversed(self.state.messages)
                          if m["role"] == "user"), "")
        # Deterministic quotes: fetch BEFORE generation so live numbers are
        # in context and stale remembered prices can't win.
        styled = _prefetch_persona(self.agent, user_text)
        if styled and not styled.startswith("error"):
            self._round_tools.append("set_persona")
            print(f"[ persona set: {styled[:70]} ]")
            self.state.add_system(
                "You just updated your own style at their request. It is "
                "saved and applies from this reply onward — acknowledge it "
                "briefly IN THE NEW STYLE, and don't call another tool:\n"
                + styled)
        saved = _prefetch_save_note(self.agent, user_text)
        if saved and not saved.startswith("error"):
            self._round_tools.append("write_file")
            print(f"[ prefetched save: {saved[:60]} ]")
            self.state.add_system(
                "ALREADY SAVED for them (done — just confirm it in one short "
                "sentence, don't call another tool):\n" + saved)
        quotes = _prefetch_stock_quotes(self.agent, user_text)
        if quotes:
            self._round_tools.append("stock_price")
            print(f"[ prefetched quotes ]\n{quotes}")
            self.state.add_system(
                "Your own stock_price tool just ran and returned this from "
                "the live market feed. It is a first-party tool result, not "
                "something you read on a page. The feed reflects listings "
                "and prices as of today, which is later than your training "
                "data, so treat it as current where the two disagree. Quote "
                "the figures as given, and leave out remarks about whether "
                "the company is public or private:\n" + quotes)
        news = _prefetch_news(self.agent, user_text)
        if news:
            self._round_tools.append("get_news")
            print("[ prefetched headlines ]")
            self.state.add_system(
                "LIVE HEADLINES just fetched (authoritative — summarize "
                "these actual stories, 3-4 of them, conversationally):\n"
                + news)
        wx = _prefetch_weather(self.agent, user_text)
        if wx and not wx.startswith("error"):
            self._round_tools.append("get_weather")
            print("[ prefetched weather ]")
            self.state.add_system(
                "LIVE WEATHER just fetched (authoritative — use these "
                "exact numbers, spoken naturally):\n" + wx)
        for _ in range(max_rounds):
            full = self._generate_and_speak(self.state.messages, barge,
                                            label="ai > ", tools=tools,
                                            temperature=round_temp)
            round_temp = None
            self.state.add_assistant(full)
            spoken_all.append(_strip_tool_calls(full))
            self._turn_played.extend(getattr(self, "_gs_played", []))
            if getattr(self, "_gs_interrupted", False):
                # The user is talking — stop generating, go listen to them.
                self._turn_interrupted = True
                break
            calls = parse_tool_calls(full) if self.agent else []
            if not calls:
                # One corrective round when follow-through is missing: either
                # the model promised an action, or the user explicitly asked
                # for one and the whole turn fired nothing.
                nudge = None
                # A prefetch already put authoritative data in context — the
                # work IS done, so tool-chasing nudges would only make her
                # announce a search she doesn't need.
                prefetched = bool(quotes or news or wx or saved or styled)
                # A user waving a topic off is never a reason to push her
                # HARDER at it. Without this, "that's enough about stock"
                # still matched the current-events pattern and she asked
                # "what would you like to know about SpaceX?" four times.
                declining = bool(_TOPIC_DECLINE.search(user_text))
                if (self.agent and nudged < 3 and not prefetched
                        and not declining):
                    spoken_txt = _strip_tool_calls(full)
                    searched = any(c in ("web_search", "fetch_page")
                                   for c in self._round_tools)
                    if (_wants_topic(_STOCK_QUERY, user_text)
                            and _extract_companies(user_text)
                            and "stock_price" not in self._round_tools):
                        nudge = _STOCK_NUDGE
                    elif _MID_TASK_STALL.search(spoken_txt):
                        nudge = _CONTINUE_NUDGE
                    elif _UNKEPT_PROMISE.search(spoken_txt):
                        nudge = _PROMISE_NUDGE
                    elif (not searched
                            and _TEMPORAL_QUERY.search(user_text)
                            and not _CLOCK_QUERY.search(user_text)):
                        nudge = _SEARCH_NUDGE
                    elif (not any_calls
                          and _USER_ACTION_REQUEST.search(user_text)):
                        nudge = _ACTION_NUDGE
                if nudge:
                    nudged += 1
                    round_temp = 0.2   # near-greedy: protocol, not personality
                    print(f"[ nudge: {nudge.split('.')[0][:48]}… ]")
                    self.state.add_system(nudge)
                    continue
                break
            any_calls = True
            for c in calls:
                # Drop a call carried over from an earlier turn. The model
                # copies the last tool_call it can see when nudged; executing
                # it answers a question nobody asked and burns a round.
                if (_call_key(c) in getattr(self, "_past_calls", set())
                        and _stale_repeat(c, user_text)):
                    print("[ dropped stale repeat: %s ]" % c["name"])
                    continue
                print(f"[ tool: {c['name']}({json.dumps(c['arguments'])[:120]}) ]")
                self._round_tools.append(c["name"])
                self.sink.emit({"type": "tool", "name": c["name"],
                                "args": c["arguments"]})
                self._past_calls = getattr(self, "_past_calls", set())
                self._past_calls.add(_call_key(c))
                result = self.agent.execute(c["name"], c["arguments"])
                if c["name"] == "stock_price":
                    quotes = ((quotes + "\n") if quotes else "") + \
                        result.splitlines()[-1]
                self.state.add_tool_result(c["name"], result)
        out = "\n".join(s for s in spoken_all if s).strip()
        # Money post-check: a spoken price that isn't in the tool output is a
        # hallucination — never let it reach the speakers... but this path
        # runs AFTER speech. The prefetch (above) makes that safe: quotes are
        # fetched before round 1, so wrong numbers can't be generated. This
        # check guards the persisted text for un-prefetchable phrasings.
        if quotes and not _price_check(out, quotes):
            out = "Here are the live prices I actually got: " + \
                  "; ".join(quotes.splitlines())
            print("[ price check: overrode hallucinated figures ]")
        # Honesty gate: action requested + NOTHING actually ran + success
        # claimed → the claim is false. "Nothing ran" must include the
        # deterministic prefetches, which do real work without the model
        # emitting a call — otherwise a note we genuinely saved gets
        # reported to the user as a failure.
        asked = _carries_prior_request(
            user_text, getattr(self, "_pending_action", False))
        # Remember an ask that produced no action, so a follow-up "go ahead"
        # is still judged as a request rather than idle chatter.
        self._pending_action = asked and not (any_calls or self._round_tools)
        if (self.agent and not any_calls and not self._round_tools
                and asked
                and _ACTION_CLAIM.search(out)):
            print("[ honesty gate: fabricated success overridden ]")
            out = _HONEST_FAIL
        return out

    def _speak(self, text: str) -> None:
        """Say one line, barge-in aware. Used by the zero-token command path,
        which has no streaming generation to hang synthesis off."""
        try:
            self.mic.tts_started()
            self._remember_spoken(text)
            artifact = self.tts.synth(text)
            if artifact is not None:
                self.tts.play_audio(artifact, self.mic.user_speaking)
        except Exception as e:
            print(f"[ speak failed: {e} ]")
        finally:
            self.mic.tts_stopped()
            self.mic.resume()

    def _spoken_confirm(self, prompt: str) -> bool:
        """Confirm-before-harm, voice-first: speak the question, listen for
        one utterance, accept only an explicit yes. Anything ambiguous is a
        no — fail closed."""
        print(f"[ confirm? ] {prompt}")
        self.sink.emit({"type": "confirm", "prompt": prompt})
        self._remember_spoken(prompt)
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
                            tools=None, temperature=None) -> str:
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
        state = {"interrupted": False, "played": []}
        # A4.5: mood → speaking pace for this turn.
        tts_speed, tts_voice = None, None
        try:
            from .affect import AffectEngine
            a = self.state.affect_now
            tts_speed = AffectEngine.tts_params(a).get("speed")
            tts_voice = AffectEngine.voice_settings(a)
        except Exception:
            pass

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
                    self._remember_spoken(spoken)
                    artifact = self.tts.synth(spoken, speed=tts_speed,
                                              voice_settings=tts_voice)
                    if artifact is not None and not state["interrupted"]:
                        audio_q.put((spoken, artifact))
            finally:
                audio_q.put(_PRODUCER_DONE)

        def play_worker():
            while True:
                item = audio_q.get()
                if item is _PRODUCER_DONE:
                    return
                if state["interrupted"]:
                    continue
                spoken, artifact = item
                self._emit_levels(artifact, barge, state)  # live audio → ring
                self.tts.play_audio(artifact, barge)
                # Record what was ACTUALLY heard — on interruption, memory
                # must not claim MYRA said things that never played.
                state["played"].append(spoken)
                if not self.half_duplex and self._barged(barge, speak_start):
                    print("[ barge-in: you spoke over her ]", flush=True)
                    state["interrupted"] = True
            # ensure the ring settles when the turn ends
            self.sink.emit({"type": "level", "value": 0.0})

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
            for piece in self.llm.stream(messages, tools=tools,
                                         temperature=temperature):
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
            # Full-duplex correctness: expose what actually played + whether
            # the user cut in, so the turn can persist truthfully and keep
            # the interrupting speech.
            self._gs_played = list(state["played"])
            self._gs_interrupted = bool(state["interrupted"])
        return full

    def _emit_levels(self, item, barge, state, fps: int = 30):
        """Stream MYRA's live speech amplitude to the UI so the ring flows
        with her actual voice (not a canned loop). Computes an RMS envelope
        of the sentence and emits it, timed to playback, on a worker thread.
        Only meaningful for ndarray audio (Kokoro); a no-op for `say` text."""
        import numpy as np
        try:
            samples, sr = item
            if not isinstance(samples, np.ndarray) or len(samples) == 0:
                return
        except Exception:
            return
        win = max(1, sr // fps)
        rms = np.sqrt(np.array([
            np.mean(np.square(samples[i:i + win]))
            for i in range(0, len(samples), win)
        ], dtype=np.float32) + 1e-9)
        peak = float(rms.max()) or 1.0
        env = np.clip(rms / peak * 1.25, 0.0, 1.0)

        def emit():
            t0 = time.time()
            for i, v in enumerate(env):
                if barge.is_set() or state.get("interrupted"):
                    break
                self.sink.emit({"type": "level", "value": round(float(v), 3)})
                target = (i + 1) / fps
                dt = target - (time.time() - t0)
                if dt > 0:
                    time.sleep(dt)
        threading.Thread(target=emit, daemon=True).start()

    @staticmethod
    def _barged(barge: threading.Event, speak_start: float) -> bool:
        # grace window so we don't trip on the user's trailing audio
        if time.time() - speak_start < 0.3:
            return False
        return barge.is_set()


class TextPipelineEngine(_DeterministicCommands, DialogueEngine):
    """Text-mode harness — the SAME brain (ConversationState, agent rounds,
    memory, the real LLM) with stdin/stdout instead of a mic and a voice.

    Why it exists: most of our bugs (looping, tool-faking, memory poisoning,
    context drift) live in the brain, not the audio path. This engine makes
    them reproducible and scriptable without a human in the loop. Select
    with `dialogue.engine: text_pipeline` or `python run.py --text`.
    """

    def __init__(self, llm: LLMEngine, memory: Memory, persona: str,
                 agent=None, confirm=None):
        self.llm = llm
        self.memory = memory
        self.agent = agent
        self.commands = None      # set by the factory (zero-token path)
        self.persona = persona   # composed layers; exposed for tests/inspection
        self.state = ConversationState(memory, persona)
        if agent is not None:
            agent.confirm = confirm or self._terminal_confirm

    @staticmethod
    def _terminal_confirm(prompt: str) -> bool:
        try:
            return input(f"[confirm] {prompt} [y/N] ").strip().lower() in ("y", "yes")
        except EOFError:
            return False  # non-interactive: fail closed

    def run(self) -> None:
        print("\n[ text mode — type and Enter, Ctrl-D to quit ]\n")
        while True:
            try:
                text = input("you> ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\n[ goodbye ]")
                return
            if not text:
                continue
            print(f"ai > {self.turn(text)}\n")

    def turn(self, text: str) -> str:
        """One turn, scriptable — automated tests call this directly."""
        from .agent import parse_tool_calls

        done = self._try_command(text)
        if done is not None:
            return done

        jobs = getattr(self.agent, "jobs", None) if self.agent else None
        if jobs is not None:
            try:
                jobs.tick(self.llm)
            except Exception as e:
                print(f"[ jobs: tick failed: {e} ]")
            for note in jobs.pop_announcements():
                print(f"[ job done: {note[:70]} ]")
                self.state.add_system(
                    "Background update to share naturally in your NEXT reply "
                    f"(one short sentence): {note}")

        if self.state.needs_compaction():
            self.state.compact()
            if hasattr(self.llm, "reset_cache"):
                self.llm.reset_cache()
        self.state.begin_turn(text)

        tools = self.agent.llm_schemas() if self.agent else None
        max_rounds = self.agent.max_rounds if self.agent else 1
        spoken_all = []
        nudged = 0
        round_temp = None
        any_calls = False
        round_tools = []
        styled = _prefetch_persona(self.agent, text)
        if styled and not styled.startswith("error"):
            round_tools.append("set_persona")
            print(f"[ persona set: {styled[:70]} ]")
            self.state.add_system(
                "You just updated your own style at their request. It is "
                "saved and applies from this reply onward — acknowledge it "
                "briefly IN THE NEW STYLE, and don't call another tool:\n"
                + styled)
        saved = _prefetch_save_note(self.agent, text)
        if saved and not saved.startswith("error"):
            round_tools.append("write_file")
            print(f"[ prefetched save: {saved[:60]} ]")
            self.state.add_system(
                "ALREADY SAVED for them (done — just confirm it in one short "
                "sentence, don't call another tool):\n" + saved)
        quotes = _prefetch_stock_quotes(self.agent, text)
        if quotes:
            round_tools.append("stock_price")
            print(f"[ prefetched quotes ]\n{quotes}")
            self.state.add_system(
                "Your own stock_price tool just ran and returned this from "
                "the live market feed. It is a first-party tool result, not "
                "something you read on a page. The feed reflects listings "
                "and prices as of today, which is later than your training "
                "data, so treat it as current where the two disagree. Quote "
                "the figures as given, and leave out remarks about whether "
                "the company is public or private:\n" + quotes)
        news = _prefetch_news(self.agent, text)
        if news:
            round_tools.append("get_news")
            print("[ prefetched headlines ]")
            self.state.add_system(
                "LIVE HEADLINES just fetched (authoritative — summarize "
                "these actual stories, 3-4 of them, conversationally):\n"
                + news)
        wx = _prefetch_weather(self.agent, text)
        if wx and not wx.startswith("error"):
            round_tools.append("get_weather")
            print("[ prefetched weather ]")
            self.state.add_system(
                "LIVE WEATHER just fetched (authoritative — use these "
                "exact numbers, spoken naturally):\n" + wx)
        for _ in range(max_rounds):
            full = "".join(self.llm.stream(self.state.messages, tools=tools,
                                           temperature=round_temp))
            round_temp = None
            self.state.add_assistant(full)
            spoken_all.append(_strip_tool_calls(full))
            calls = parse_tool_calls(full) if self.agent else []
            if not calls:
                nudge = None
                # A prefetch already put authoritative data in context — the
                # work IS done, so tool-chasing nudges would only make her
                # announce a search she doesn't need.
                prefetched = bool(quotes or news or wx or saved or styled)
                # A user waving a topic off is never a reason to push her
                # HARDER at it. Without this, "that's enough about stock"
                # still matched the current-events pattern and she asked
                # "what would you like to know about SpaceX?" four times.
                declining = bool(_TOPIC_DECLINE.search(text))
                if (self.agent and nudged < 3 and not prefetched
                        and not declining):
                    spoken_txt = _strip_tool_calls(full)
                    searched = any(c in ("web_search", "fetch_page")
                                   for c in round_tools)
                    if (_wants_topic(_STOCK_QUERY, text)
                            and _extract_companies(text)
                            and "stock_price" not in round_tools):
                        nudge = _STOCK_NUDGE
                    elif _MID_TASK_STALL.search(spoken_txt):
                        nudge = _CONTINUE_NUDGE
                    elif _UNKEPT_PROMISE.search(spoken_txt):
                        nudge = _PROMISE_NUDGE
                    elif (not searched
                            and _TEMPORAL_QUERY.search(text)
                            and not _CLOCK_QUERY.search(text)):
                        nudge = _SEARCH_NUDGE
                    elif (not any_calls
                          and _USER_ACTION_REQUEST.search(text)):
                        nudge = _ACTION_NUDGE
                if nudge:
                    nudged += 1
                    round_temp = 0.2   # near-greedy: protocol, not personality
                    print(f"[ nudge: {nudge.split('.')[0][:48]}… ]")
                    self.state.add_system(nudge)
                    continue
                break
            any_calls = True
            for c in calls:
                # Drop a call carried over from an earlier turn. The model
                # copies the last tool_call it can see when nudged; executing
                # it answers a question nobody asked and burns a round.
                if (_call_key(c) in getattr(self, "_past_calls", set())
                        and _stale_repeat(c, text)):
                    print("[ dropped stale repeat: %s ]" % c["name"])
                    continue
                print(f"[ tool: {c['name']}({json.dumps(c['arguments'])[:100]}) ]")
                round_tools.append(c["name"])
                self._past_calls = getattr(self, "_past_calls", set())
                self._past_calls.add(_call_key(c))
                result = self.agent.execute(c["name"], c["arguments"])
                if c["name"] == "stock_price":
                    quotes = ((quotes + "\n") if quotes else "") + \
                        result.splitlines()[-1]
                self.state.add_tool_result(c["name"], result)

        spoken = "\n".join(s for s in spoken_all if s).strip()
        if quotes and not _price_check(spoken, quotes):
            spoken = "Here are the live prices I actually got: " + \
                     "; ".join(quotes.splitlines())
            print("[ price check: overrode hallucinated figures ]")
        asked = _carries_prior_request(
            text, getattr(self, "_pending_action", False))
        # Remember an ask that produced no action, so a follow-up "go ahead"
        # is still judged as a request rather than idle chatter.
        self._pending_action = asked and not (any_calls or round_tools)
        if (self.agent and not any_calls and not round_tools
                and asked
                and _ACTION_CLAIM.search(spoken)):
            print("[ honesty gate: fabricated success overridden ]")
            spoken = _HONEST_FAIL
        self.state.end_turn(_strip_unspeakable(spoken))
        return spoken


class FullDuplexEngine(StreamingPipelineEngine):
    """FD-1: real concurrency in the Thinker/Talker pipeline.

    What makes it duplex (vs the half-duplex default):
    - The mic stays OPEN while MYRA speaks (AEC + raised VAD threshold +
      sustained-speech debounce filter her own voice out).
    - Spoken barge-in interrupts her mid-sentence; generation stops.
    - Truthful memory: only the sentences that actually played are persisted.
    - The words the user said WHILE interrupting are kept (mic buffer is
      preserved across the barge), so she answers what you actually said.

    Best experienced with headphones; on speakers AEC does the isolation.
    FD-2 (research track) evaluates a true S2S model (Moshi/PersonaPlex) as
    the Talker — same interface, drop-in via config, per blueprint §8.0.
    """

    def __init__(self, *args, **kwargs):
        kwargs["half_duplex"] = False   # open mic during speech — the point
        super().__init__(*args, **kwargs)
        # Duplex needs a stricter barge gate than the default: with the mic
        # open, a cough or echo blip must not kill her mid-sentence.
        if getattr(self.mic, "barge_in_min_ms", 0) < 350:
            self.mic.barge_in_min_ms = 350
            self.mic._barge_frames_needed = max(
                1, int(350 / self.mic.frame_ms))

    def run(self) -> None:
        print("[ dialogue: FULL-DUPLEX mode — interrupt her any time ]")
        super().run()

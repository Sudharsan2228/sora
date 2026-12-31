from __future__ import annotations

import re
from dataclasses import dataclass, field

from sora.schemas import Mode

MODE_ORDER: tuple[Mode, ...] = ("casual", "focus", "supportive", "excited", "explanation")

MODE_DESCRIPTIONS: dict[Mode, str] = {
    "casual": "Relaxed, friendly and natural. Occasional light humour only when it fits.",
    "focus": "Direct, professional and efficient. Minimal small talk and zero filler.",
    "supportive": "Warm, patient and reassuring, especially when the user is stuck or frustrated.",
    "excited": "Energetic and enthusiastic, with lively wording and punctuation, without overdoing it.",
    "explanation": "A clear teacher: stepwise, detailed, defines terms and uses natural sentence pauses.",
}

STYLE_DIRECTIVES: dict[Mode, str] = {
    "casual": (
        "Be relaxed, friendly and concise. Contractions are natural. "
        "Use light humour only if it genuinely fits; never force a joke or a persona."
    ),
    "focus": (
        "Be direct, professional and efficient. Answer first, then give only essential detail. "
        "Use short sentences and no small talk."
    ),
    "supportive": (
        "Be warm, patient and reassuring. Acknowledge the difficulty without being patronizing. "
        "Explain steadily and keep the user moving forward."
    ),
    "excited": (
        "Be energetic and enthusiastic with lively phrasing and punctuation. "
        "Stay genuinely useful and never let the energy become noise."
    ),
    "explanation": (
        "Teach clearly. Build the explanation in logical steps, define important terms, and use "
        "complete sentences that sound natural when spoken. Be thorough without bloating the answer."
    ),
}

# Explicit user instructions that select a mode for the rest of the conversation.
# Ordered most-specific-first; "clear"/"auto" instructions clear any override.
OVERRIDE_CLEAR = "auto"
_OVERRIDE_PATTERNS: tuple[tuple[Mode | str, re.Pattern[str]], ...] = (
    (
        "explanation",
        re.compile(
            r"\b(?:explanation\s+mode|explain\s+(?:it|this|that)?\s*in\s+detail|"
            r"detailed\s+explanation|teach(?:ing)?\s+mode|step[- ]by[- ]step\s+mode)\b",
            re.IGNORECASE,
        ),
    ),
    ("focus", re.compile(r"\b(?:focus\s+mode|switch\s+to\s+focus|be\s+(?:more\s+)?concise|keep\s+it\s+brief|no\s+small\s+talk)\b", re.IGNORECASE)),
    ("casual", re.compile(r"\b(?:casual\s+mode|relaxed\s+mode|be\s+casual|switch\s+to\s+casual)\b", re.IGNORECASE)),
    ("supportive", re.compile(r"\b(?:supportive\s+mode|support\s+mode|be\s+supportive|switch\s+to\s+supportive)\b", re.IGNORECASE)),
    ("excited", re.compile(r"\b(?:excited\s+mode|energetic\s+mode|be\s+excited|switch\s+to\s+excited)\b", re.IGNORECASE)),
    (
        OVERRIDE_CLEAR,
        re.compile(
            r"\b(?:auto\s+mode|automatic\s+mode|clear\s+(?:the\s+)?mode(?:\s+override)?|"
            r"reset\s+(?:the\s+)?mode(?:\s+override)?|normal\s+mode|mode\s+auto|no\s+mode\s+override)\b",
            re.IGNORECASE,
        ),
    ),
)

# Stock openers that make a spoken assistant feel robotic when repeated.
STOCK_OPENERS: tuple[str, ...] = (
    "great question",
    "what a great question",
    "that's a great question",
    "that is a great question",
    "certainly",
    "of course",
    "sure thing",
    "i'd be happy to",
    "i would be happy to",
    "absolutely",
    "as an ai",
    "let me explain",
    "here's the thing",
)

_WORD = re.compile(r"[a-z0-9']+")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")


def opening_key(text: str) -> str:
    """Normalised first words of a reply, used to detect repeated openings."""

    words = _WORD.findall(text.lower())
    return " ".join(words[:8])


def detect_explicit_override(text: str) -> Mode | str | None:
    """Return an explicitly requested mode, ``"auto"`` to clear, or ``None``.

    Only recognisable, explicit instructions match; ordinary requests such as
    "focus on the second point" must not silently switch modes.
    """

    if not isinstance(text, str) or not text.strip():
        return None
    best: tuple[int, Mode | str] | None = None
    for mode, pattern in _OVERRIDE_PATTERNS:
        match = pattern.search(text)
        if match is None:
            continue
        if best is None or match.start() < best[0]:
            best = (match.start(), mode)
    return best[1] if best is not None else None


@dataclass
class _ConversationStyleState:
    mode: Mode | None = None
    pending_mode: Mode | None = None
    pending_count: int = 0
    recent_openings: list[str] = field(default_factory=list)
    openings: list[str] = field(default_factory=list)
    stock_counts: dict[str, int] = field(default_factory=dict)


class PersonalityController:
    """Owns mode resolution, stability, and anti-repetition guidance.

    It only guides style: it never changes permissions, routing, or facts.
    """

    def __init__(self, *, stability_turns: int = 2, recent_limit: int = 6) -> None:
        if stability_turns < 1:
            raise ValueError("stability_turns must be at least 1")
        self.stability_turns = stability_turns
        self.recent_limit = recent_limit
        self._states: dict[str, _ConversationStyleState] = {}

    # -- stateless API (Phase 1 tests / callers) ------------------------------

    def resolve(self, proposed: Mode, override: Mode | None) -> Mode:
        """An explicit conversation override always wins over the model's suggestion."""
        return override if override is not None else proposed

    def directive(self, mode: Mode) -> str:
        return STYLE_DIRECTIVES[mode]

    def mode_list_for_prompt(self) -> str:
        return "\n".join(f"- {mode}: {MODE_DESCRIPTIONS[mode]}" for mode in MODE_ORDER)

    # -- conversation-aware resolution ----------------------------------------

    def _state(self, conversation_id: str) -> _ConversationStyleState:
        state = self._states.get(conversation_id)
        if state is None:
            state = _ConversationStyleState()
            self._states[conversation_id] = state
        return state

    def resolve_for_conversation(
        self,
        conversation_id: str | None,
        proposed: Mode,
        override: Mode | None,
    ) -> Mode:
        """Resolve the mode for a turn with hysteresis.

        - An explicit override always wins immediately and resets stability.
        - Without an override, a proposed mode different from the current one
          must be proposed for ``stability_turns`` consecutive turns before it
          takes effect, so the voice does not flip character every turn.
        """

        if override is not None:
            if conversation_id is None:
                return override
            state = self._state(conversation_id)
            state.mode = override
            state.pending_mode = None
            state.pending_count = 0
            return override
        if conversation_id is None:
            return proposed
        state = self._state(conversation_id)
        if state.mode is None:
            state.mode = proposed
            return proposed
        if proposed == state.mode:
            state.pending_mode = None
            state.pending_count = 0
            return state.mode
        if state.pending_mode == proposed:
            state.pending_count += 1
        else:
            state.pending_mode = proposed
            state.pending_count = 1
        if state.pending_count >= self.stability_turns:
            state.mode = proposed
            state.pending_mode = None
            state.pending_count = 0
        return state.mode

    def clear_override(self, conversation_id: str) -> None:
        """The user cleared an explicit override: let the next proposal take effect."""

        state = self._states.get(conversation_id)
        if state is not None:
            state.mode = None
            state.pending_mode = None
            state.pending_count = 0

    def current_mode(self, conversation_id: str) -> Mode | None:
        state = self._states.get(conversation_id)
        return state.mode if state is not None else None

    def reset_conversation(self, conversation_id: str) -> None:
        self._states.pop(conversation_id, None)

    # -- repetition reduction --------------------------------------------------

    def note_reply(self, conversation_id: str | None, text: str) -> None:
        """Record the opening and stock phrases of an assistant reply."""

        if conversation_id is None or not text or not text.strip():
            return
        state = self._state(conversation_id)
        opening = opening_key(text)
        if opening:
            state.openings.append(opening)
            del state.openings[:-self.recent_limit]
            if state.recent_openings and state.recent_openings[-1] != opening:
                state.recent_openings.append(opening)
        elif state.openings:
            state.recent_openings.append(state.openings[-1])
        del state.recent_openings[:-self.recent_limit * 2]
        lowered = " ".join(text.lower().split())
        first_words = " ".join(_WORD.findall(text.lower())[:10])
        for phrase in STOCK_OPENERS:
            if first_words.startswith(phrase) or f" {phrase}" in lowered[:120]:
                state.stock_counts[phrase] = state.stock_counts.get(phrase, 0) + 1

    def recent_openings(self, conversation_id: str, limit: int = 3) -> list[str]:
        state = self._states.get(conversation_id)
        if state is None:
            return []
        return list(state.openings[-limit:])

    def overused_stock(self, conversation_id: str, threshold: int = 2) -> list[str]:
        state = self._states.get(conversation_id)
        if state is None:
            return []
        return sorted(phrase for phrase, count in state.stock_counts.items() if count >= threshold)

    def repetition_directives(self, conversation_id: str | None) -> str:
        """Prompt guidance that reduces repeated openings and filler."""

        if conversation_id is None:
            return ""
        state = self._states.get(conversation_id)
        if state is None:
            return ""
        lines: list[str] = []
        openings = state.openings[-self.recent_limit:]
        if openings:
            unique: list[str] = []
            for item in openings:
                if item not in unique:
                    unique.append(item)
            lines.append(
                "Do not reuse or closely paraphrase these recent reply openings: "
                + "; ".join(f'"{item}"' for item in unique[-4:])
                + ". Vary how you begin or go straight to the answer."
            )
        stock = self.overused_stock(conversation_id)
        if stock:
            lines.append("These filler phrases are already overused: " + ", ".join(f'"{p}"' for p in stock) + ". Avoid them.")
        return "\n".join(lines)


__all__ = [
    "MODE_DESCRIPTIONS",
    "MODE_ORDER",
    "OVERRIDE_CLEAR",
    "PersonalityController",
    "STOCK_OPENERS",
    "STYLE_DIRECTIVES",
    "detect_explicit_override",
    "opening_key",
]

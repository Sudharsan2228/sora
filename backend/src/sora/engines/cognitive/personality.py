from __future__ import annotations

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


class PersonalityController:
    """Owns mode resolution and style directives. It never changes permissions or facts."""

    def resolve(self, proposed: Mode, override: Mode | None) -> Mode:
        """An explicit conversation override always wins over the model's suggestion."""
        return override if override is not None else proposed

    def directive(self, mode: Mode) -> str:
        return STYLE_DIRECTIVES[mode]

    def mode_list_for_prompt(self) -> str:
        return "\n".join(f"- {mode}: {MODE_DESCRIPTIONS[mode]}" for mode in MODE_ORDER)

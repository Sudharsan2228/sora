from __future__ import annotations

from dataclasses import dataclass

from sora.config import Settings
from sora.conversation.service import TurnService
from sora.core.events import EventBus
from sora.engines.cognitive.personality import PersonalityController
from sora.engines.cognitive.structured import StructuredGenerator
from sora.engines.execution.gateway import ExecutionGateway
from sora.engines.memory import MemoryStore
from sora.engines.orchestration.orchestrator import Orchestrator
from sora.engines.perception.service import PerceptionService
from sora.engines.perception.windows import WindowsForegroundObserver
from sora.engines.planning.planner import Planner
from sora.engines.security.audit import AuditLogger
from sora.engines.security.policy import SecurityEngine
from sora.engines.skills.registry import SkillRegistry
from sora.engines.skills.workflows import WorkflowStore
from sora.engines.verification.service import VerificationService
from sora.inference.base import ModelProvider
from sora.persistence.conversations import ConversationRepository
from sora.persistence.database import Database
from sora.persistence.tasks import TaskRepository
from sora.persistence.voice import (
    VoiceProfileRepository,
    VoiceSessionRepository,
    VoiceSettingsRepository,
)
from sora.presence.service import PresenceService
from sora.presence.power import PowerCoordinator
from sora.voice.profiles import VoiceProfileService
from sora.voice.service import VoiceService


@dataclass(slots=True)
class Services:
    settings: Settings
    db: Database
    events: EventBus
    repository: ConversationRepository
    provider: ModelProvider
    structured: StructuredGenerator
    personality: PersonalityController
    presence: PresenceService
    turns: TurnService
    # Phase 2: Agent Intelligence & Safety Kernel
    tasks: TaskRepository
    skills: SkillRegistry
    security: SecurityEngine
    audit: AuditLogger
    perception: PerceptionService
    windows: WindowsForegroundObserver
    verification: VerificationService
    executor: ExecutionGateway
    planner: Planner
    orchestrator: Orchestrator
    # Phase 3: Voice MVP & Real-Time Personality
    voice_profiles: VoiceProfileService
    voice_profile_repository: VoiceProfileRepository
    voice_sessions: VoiceSessionRepository
    voice_settings: VoiceSettingsRepository
    voice: VoiceService
    power: PowerCoordinator
    memory: MemoryStore
    workflows: WorkflowStore

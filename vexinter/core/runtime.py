from __future__ import annotations

from ..identity import IdentityAwareAuthorizer, IdentityService, MessageService
from .coordinated import CoordinatedRecovery
from .coordinator import Coordinator
from .followup import FollowupScheduler
from .memory import MemoryService
from .recovery import HumanDecisionQueue, RecoveryEngine
from .statemachine import ExecutionTracker
from .store import InMemoryEventStore
from .taskrun import TaskRun
from .tools import Intermediary, SourceRouter, StaticAuthorizer
from .verifier import Verifier


class LocalRuntime:
    """Ensambla todos los componentes en un proceso (modalidad §12.1).

    `authenticated=False` equivale a StaticAuthorizer permisivo — SOLO
    para desarrollo y pruebas (§14). Con `authenticated=True`, toda
    invocación y todo mensaje exigen credencial válida (fail-closed).
    """

    def __init__(self, adapters, authorizer=None, identity_service=None,
                 authenticated=False, followup_delay_s=30.0, store=None):
        self.followup_delay_s = followup_delay_s
        self.store = store or InMemoryEventStore()
        self.tracker = ExecutionTracker(self.store)
        self.identity = identity_service or IdentityService(self.store)
        self.messaging = MessageService(self.identity, self.store)
        self.router = SourceRouter(adapters)
        self.verifier = Verifier(self.store, self.router)
        if authorizer is None:
            authorizer = (IdentityAwareAuthorizer(self.identity)
                          if authenticated else StaticAuthorizer())
        self.intermediary = Intermediary(self.store, authorizer, adapters)
        self.human_queue = HumanDecisionQueue(self.store, self.verifier,
                                               self.intermediary, self.tracker)
        self.recovery = RecoveryEngine(self.store, self.verifier,
                                        self.intermediary, self.human_queue,
                                        tracker=self.tracker)
        self.coordinated = CoordinatedRecovery(self.store, self.intermediary,
                                               self.verifier, self.router,
                                               self.human_queue, self.tracker)
        self.scheduler = FollowupScheduler(self.store, self.verifier,
                                            self.recovery, self.tracker)
        self.memory = MemoryService(self.store)
        self.coordinator = Coordinator(self.intermediary, self.verifier,
                                       self.router, self.coordinated,
                                       self.tracker)
        self.runs: dict[str, TaskRun] = {}
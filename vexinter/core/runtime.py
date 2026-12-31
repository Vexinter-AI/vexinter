from __future__ import annotations

import logging
import os
import sys

from ..identity import IdentityAwareAuthorizer, IdentityService, MessageService
from .coordinated import CoordinatedRecovery
from .coordinator import Coordinator
from .events import EventDraft, EventType
from .followup import FollowupScheduler
from .memory import LessonExtractor, MemoryDecay, MemoryIndex, MemoryService
from .multiagent import AgentMessaging, MultiAgentOrchestrator, SubTaskManager
from .observability import (
    CircuitBreaker,
    ConfigValidator,
    GracefulShutdown,
    HealthChecker,
    HealthStatus,
    RateLimiter,
    prometheus_metrics,
    setup_structured_logging,
)
from .policy import PolicyEngine
from .recovery import HumanDecisionQueue, RecoveryEngine
from .redteam import RedTeamEngine
from .statemachine import ExecutionTracker
from .store import EventQuery, InMemoryEventStore
from .taskrun import TaskRun
from .templates import ConditionTemplateService
from .tools import (
    Intermediary,
    SourceRouter,
    SourceUnavailable,
    StaticAuthorizer,
)
from .verifier import Verifier


class LocalRuntime:
    """Assembles all components in a single process (modality).

    `authenticated=False` is equivalent to a permissive StaticAuthorizer -
    ONLY for development and testing. With `authenticated=True`,
    every invocation and every message requires a valid credential
    (fail-closed).
    """

    def __init__(self, adapters, authorizer=None, identity_service=None,
                 authenticated=False, followup_delay_s=30.0, store=None):
        self.followup_delay_s = followup_delay_s
        self.store = store or InMemoryEventStore()
        self.tracker = ExecutionTracker(self.store)
        self.identity = identity_service or IdentityService(self.store)
        self.messaging = MessageService(self.identity, self.store)
        # Red Team Engine (Phase 5): wrap adapters BEFORE building the
        # router/verifier/intermediary so each is created exactly once.
        self.redteam = RedTeamEngine(self.store)
        wrapped_adapters = [
            self.redteam.wrap_adapter(a.system, a) for a in adapters]
        self.router = SourceRouter(wrapped_adapters)
        # Re-apply recorded staleness-bound re-declarations: the
        # BOUND_REDECLARED event is the durable promise, the adapter
        # attribute is only its in-memory projection. Without this a
        # restart would silently revert an operator's re-declaration
        # while the log still claimed it happened.
        latest_bounds: dict[str, tuple] = {}
        for e in self.store.query(EventQuery(
                types={EventType.BOUND_REDECLARED}, limit=10000)):
            p = e.payload or {}
            s = p.get("system")
            if not s or "new_bound_s" not in p:
                continue
            if s not in latest_bounds or e.ts > latest_bounds[s][0]:
                latest_bounds[s] = (e.ts, p["new_bound_s"])
        for s, (_, nb) in latest_bounds.items():
            try:
                self.router.set_staleness_bound(
                    s, float(nb) if nb is not None else None)
            except SourceUnavailable:
                pass  # adapter removed since the declaration
        self.verifier = Verifier(self.store, self.router)
        if authorizer is None:
            authorizer = (IdentityAwareAuthorizer(self.identity)
                          if authenticated else StaticAuthorizer())
        # Policy Engine (Phase 4)
        policy_engine = PolicyEngine(self.store)
        self.intermediary = Intermediary(
            self.store, authorizer, wrapped_adapters,
            policy_engine=policy_engine)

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
        # Advanced Memory & Learning (Phase 6)
        lesson_extractor = LessonExtractor()
        memory_index = MemoryIndex()
        memory_decay = MemoryDecay()
        self.memory = MemoryService(self.store, lesson_extractor=lesson_extractor,
                                     memory_index=memory_index, memory_decay=memory_decay)
        # Operator-approved verification condition templates: agents
        # flagged at enrollment may only verify against these.
        self.condition_templates = ConditionTemplateService(self.store)
        # Multi-agent Orchestration (Phase 7)
        self.subtasks = SubTaskManager(self.store, self._create_task_run)
        self.agent_messaging = AgentMessaging(self.store)
        self.orchestrator = MultiAgentOrchestrator(self.subtasks, self.agent_messaging)
        self.coordinator = Coordinator(self.intermediary, self.verifier,
                                       self.router, self.coordinated,
                                       self.tracker)
        self.runs: dict[str, TaskRun] = {}

        # Production Hardening (Phase 8): Observability & Resilience
        # Validate configuration at startup (only if VEXINTER_ADMIN_TOKEN is defined, or not in non-strict test/dev mode)
        admin_token_env = os.environ.get("VEXINTER_ADMIN_TOKEN")
        dev_mode = os.environ.get("VEXINTER_DEV_MODE") == "1"
        if not admin_token_env:
            # The convenience default exists ONLY for tests and explicit
            # dev mode, never silently in production.
            if dev_mode or "pytest" in sys.modules:
                # Random per-process token: even if DEV_MODE leaks into a
                # shared environment, the admin credential is not a
                # publicly known constant from the source code.
                import secrets
                os.environ["VEXINTER_ADMIN_TOKEN"] = secrets.token_hex(24)
            else:
                raise RuntimeError(
                    "VEXINTER_ADMIN_TOKEN is not set. Configure it, or run "
                    "with VEXINTER_DEV_MODE=1 for local development only.")

        valid, errors = ConfigValidator.validate()
        if not valid and not dev_mode:
            raise RuntimeError(f"Invalid configuration: {errors}")

        # Configure structured logging
        log_level = os.environ.get("VEXINTER_LOG_LEVEL", "INFO")
        log_json = os.environ.get("VEXINTER_LOG_JSON", "1") in ("1", "true", "True")
        setup_structured_logging(log_level, log_json)

        # Health checker
        self.health_checker = HealthChecker(self.store, {
            "store": self.store,
            "tracker": self.tracker,
            "verifier": self.verifier,
            "intermediary": self.intermediary,
        })

        # Graceful shutdown
        self.shutdown = GracefulShutdown()
        self.shutdown.register(self._shutdown_handler)

        # Rate limiter - Distributed Redis support
        rate_limit_rps = float(os.environ.get("VEXINTER_RATE_LIMIT_RPS", "100"))
        rate_limit_burst = int(os.environ.get("VEXINTER_RATE_LIMIT_BURST", "20"))
        redis_url = os.environ.get("VEXINTER_REDIS_URL")
        redis_client = None
        if redis_url:
            try:
                import redis  # type: ignore[import-not-found]
                redis_client = redis.from_url(redis_url, decode_responses=False)
                # Check the connection
                redis_client.ping()
                logging.getLogger("vexinter.runtime").info(
                    "Redis connected for distributed rate limiting and circuit breaker",
                    extra={"extra_fields": {"redis_url": redis_url}}
                )
            except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
                logging.getLogger("vexinter.runtime").warning(
                    f"Could not connect to Redis ({redis_url}), using local mode: {e}"
                )
                redis_client = None
        
        self.rate_limiter = self._build_rate_limiter(
            rate_limit_rps, rate_limit_burst, redis_client)

        # Circuit breakers for external adapters - Redis support
        self.circuit_breakers: dict[str, CircuitBreaker] = {}
        self._redis_client = redis_client

        # Prometheus metrics
        self.metrics = prometheus_metrics

    @staticmethod
    def _store_is_durable(store) -> bool:
        """True when the event store is shared across processes
        (Postgres), the signal that per-client limits must be
        event-sourced to survive N replicas."""
        try:
            from ..store_pg import PostgresEventStore
            return isinstance(store, PostgresEventStore)
        except ImportError:
            return False

    def _build_rate_limiter(self, rate: float, burst: int, redis_client):
        """Picks the rate-limit backend:
        VEXINTER_RATE_LIMIT_BACKEND=redis|store|memory (default auto:
        Redis when VEXINTER_REDIS_URL connects, the event store when it
        is Postgres-backed, in-memory otherwise)."""
        from .observability import DistributedRateLimiter
        backend = os.environ.get(
            "VEXINTER_RATE_LIMIT_BACKEND", "auto").lower()
        if backend == "store" or (
                backend == "auto" and redis_client is None
                and self._store_is_durable(self.store)):
            return DistributedRateLimiter(self.store, rate, burst)
        return RateLimiter(rate, burst, redis_client=redis_client)

    def _shutdown_handler(self):
        """Graceful shutdown handler."""
        # Cancel in-flight tasks
        for run in self.runs.values():
            if not run.completed:
                run.completed = True
        # Close store connections if applicable
        if hasattr(self.store, "close"):
            self.store.close()

    def health_check(self) -> HealthStatus:
        """Component health check, delegates to the real probes
        (liveness/readiness/startup) instead of a hardcoded HEALTHY."""
        return self.health_checker.full_health().status

    def redeclare_staleness_bound(self, system: str,
                                  bound_s: float | None) -> dict:
        """Operator re-declaration of a system's read-after-write bound.

        The only sanctioned way to change the promise: it mutates the
        adapter, appends a BOUND_REDECLARED event (old/new bound) and
        lets bound-violation metrics grade only verdicts newer than
        this declaration. Vexinter never widens a bound on its own."""
        if bound_s is not None and bound_s < 0:
            raise ValueError("staleness_bound_s must be >= 0 or None")
        old = self.router.set_staleness_bound(system, bound_s)
        self.store.append(EventDraft(
            type=EventType.BOUND_REDECLARED,
            payload={"system": system, "old_bound_s": old,
                     "new_bound_s": bound_s}), stream="bounds")
        return {"system": system, "old_bound_s": old,
                "new_bound_s": bound_s}

    def _create_task_run(self, task_id: str, execution_id: str, agent_id: str,
                          objective: str, condition: dict, input: dict,
                          instance_id: str | None = None,
                          credential_id: str | None = None) -> TaskRun:
        """Factory to create a TaskRun (used by SubTaskManager)."""
        from .taskrun import TaskRun
        return TaskRun(
            task_id=task_id,
            execution_id=execution_id,
            agent_id=agent_id,
            objective=objective,
            condition=condition,
            input=input,
            instance_id=instance_id,
            credential_id=credential_id,
        )
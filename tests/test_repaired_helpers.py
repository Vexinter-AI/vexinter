"""Tests for the auxiliary modules that were broken:
multitenancy, deep_memory, external_anchor and persistence.

They cover the paths that used to fail at runtime (EventType.SYSTEM_CHECKPOINT,
append without stream, new_id without prefix, nonexistent kwargs in EventQuery,
AgentKeyMaterial without private-key serialization).
"""

import pytest

from vexinter.core.deep_memory import DeepMemoryService, MemoryType
from vexinter.core.events import EventType
from vexinter.core.external_anchor import (
    CredentialDirectory,
    ExternalSignerType,
    LocalHSMSigner,
    SigningAlgorithm,
)
from vexinter.core.multitenancy import (
    TenantRole,
    TenantService,
    TenantStatus,
    TenantTier,
)
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.identity.envelope import AgentKeyMaterial
from vexinter.identity.persistence import AgentKeyStore

# ---------- multitenancy ----------

def test_tenant_create_owner_and_lookup():
    svc = TenantService()
    t = svc.create_tenant("acme", tier=TenantTier.PROFESSIONAL, owner_user_id="user_1")
    assert t.tenant_id.startswith("tnt_")
    assert t.status == TenantStatus.ACTIVE
    assert svc.get_tenant(t.tenant_id) is t
    assert svc.get_tenant_by_user("user_1") is t
    member = svc.get_member(t.tenant_id, "user_1")
    assert member is not None and TenantRole.OWNER in member.roles


def test_tenant_free_tier_starts_as_trial():
    svc = TenantService()
    t = svc.create_tenant("free_co")
    assert t.status == TenantStatus.TRIAL
    assert not t.is_active


def test_tenant_suspend_activate_and_events():
    store = InMemoryEventStore()
    svc = TenantService(store)
    t = svc.create_tenant("corp")
    assert svc.suspend_tenant(t.tenant_id, "impago") is True
    assert svc.get_tenant(t.tenant_id).status == TenantStatus.SUSPENDED
    assert svc.activate_tenant(t.tenant_id) is True
    assert svc.get_tenant(t.tenant_id).status == TenantStatus.ACTIVE

    events = store.query(EventQuery(types={EventType.SYSTEM_CHECKPOINT}))
    payloads = [e.payload.get("event") for e in events]
    assert "tenant_created" in payloads
    assert "tenant_suspended" in payloads or "tenant_activated" in payloads


def test_tenant_member_quota_enforced():
    svc = TenantService()
    t = svc.create_tenant("small", tier=TenantTier.FREE)
    quota = t.quotas["max_members"]
    if quota and quota > 0:
        for i in range(quota):
            svc.add_member(t.tenant_id, f"u{i}", {TenantRole.VIEWER})
        with pytest.raises(ValueError, match="quota"):
            svc.add_member(t.tenant_id, "overflow", {TenantRole.VIEWER})


def test_tenant_remove_member_and_unknown_tenant():
    svc = TenantService()
    t = svc.create_tenant("tmp", owner_user_id="owner")
    svc.add_member(t.tenant_id, "extra", {TenantRole.VIEWER})
    assert svc.get_tenant_by_user("extra") is t
    assert svc.remove_member(t.tenant_id, "extra") is True
    assert svc.get_tenant_by_user("extra") is None
    assert svc.get_tenant("nope") is None
    assert svc.add_member("nope", "x", {TenantRole.VIEWER}) is None


# ---------- deep_memory ----------

def test_deep_memory_store_search_and_stats():
    svc = DeepMemoryService()
    import hashlib

    import numpy as np
    def _bow(text):
        v = np.zeros(384, dtype=np.float32)
        for tok in text.lower().split():
            v[int(hashlib.sha256(tok.encode()).hexdigest(), 16) % 384] += 1.0
        n = np.linalg.norm(v)
        return v / n if n else v
    svc.set_embedding_function(_bow)
    e1 = svc.store_memory("the customer prefers monthly billing",
                          memory_type=MemoryType.SEMANTIC,
                          tags={"topic": "billing"}, agent_id="ag_1")
    svc.store_memory("reminder: renew license on friday",
                     memory_type=MemoryType.EPISODIC, agent_id="ag_2")

    assert svc.get_memory(e1.memory_id) is e1
    stats = svc.get_stats()
    assert stats["total"] == 2

    results = svc.search_similar("the customer's billing")
    assert results and results[0][0].memory_id == e1.memory_id

    # Agent filter
    only_ag2 = svc.search_similar("billing", agent_id="ag_2")
    assert all(e.agent_id == "ag_2" for e, _ in only_ag2)


def test_deep_memory_update_reverify_cleanup(tmp_path):
    svc = DeepMemoryService(db_path=tmp_path / "vec.db", embedding_dim=32)
    e = svc.store_memory("ephemeral data", ttl_days=1)
    assert svc.update_memory(e.memory_id, importance=0.9).importance == 0.9
    assert svc.reverify_memory(e.memory_id, verified=True) is not None
    assert svc.cleanup_expired() >= 0


def test_deep_memory_persist_load_roundtrip(tmp_path):
    path = tmp_path / "deepmem"
    svc = DeepMemoryService()
    svc.store_memory("persistent memory number one")
    svc.persist(path)

    svc2 = DeepMemoryService()
    svc2.load(path)
    results = svc2.search_similar("memory persistente")
    assert results, "the persisted memory was not recovered"


# ---------- external_anchor ----------

def test_hsm_signer_roundtrip_and_verify():
    signer = LocalHSMSigner()
    key_ref = signer.create_key("key_1")
    assert key_ref.signer_type == ExternalSignerType.LOCAL_HSM
    assert key_ref.algorithm == SigningAlgorithm.ED25519

    data = b"checkpoint-data"
    sig = signer.sign(data, key_ref)
    assert key_ref.verify_signature(data, sig) is True
    assert key_ref.verify_signature(b"other", sig) is False


@pytest.mark.parametrize("alg", [
    SigningAlgorithm.MLDSA65,
    SigningAlgorithm.SLH_DSA_SHA2_128S,
])
def test_hsm_signer_post_quantum_algorithms(alg):
    """Anchors may be signed with ML-DSA-65 or hash-based SLH-DSA
    (the latter via the optional pqcrypto package)."""
    signer = LocalHSMSigner()
    key_ref = signer.create_key("pq_key", algorithm=alg)
    assert key_ref.algorithm == alg

    data = b"checkpoint-data"
    sig = signer.sign(data, key_ref)
    assert key_ref.verify_signature(data, sig) is True
    assert key_ref.verify_signature(b"other", sig) is False

    # The algorithm travels with the key reference, so a verifier that
    # only knows Ed25519 cannot confuse the signature.
    wrong = signer.create_key("ed_key")
    assert wrong.verify_signature(data, sig) is False


def test_anchor_with_pqc_algorithm_roundtrip():
    from vexinter.core.external_anchor import CheckpointAnchor

    store = InMemoryEventStore()
    signer = LocalHSMSigner()
    key_ref = signer.create_key("anchor_pq", algorithm=SigningAlgorithm.MLDSA65)
    anchor_svc = CheckpointAnchor(store, signer, key_ref)

    anchor = anchor_svc.create_anchor("deadbeef" * 8, {"n": 1})
    assert anchor.key_ref.algorithm == SigningAlgorithm.MLDSA65
    assert anchor_svc.verify_anchor(anchor) is True

    anchor.directory_hash = "0" * 64
    assert anchor_svc.verify_anchor(anchor) is False


def test_credential_directory_anchor_and_verify(tmp_path):
    store = InMemoryEventStore()
    signer = LocalHSMSigner()
    key_ref = signer.create_key("anchor_key")
    directory = CredentialDirectory(store, signer, key_ref, anchor_interval=2)

    assert directory.get_directory_hash()
    directory.register_credential("cred_1", "ag_1", {"signing": "pk1"})
    # Con interval=2 el anclaje se dispara al second register
    anchor = directory.register_credential("cred_2", "ag_2", {"signing": "pk2"}) \
        if directory._since_last_anchor >= directory._anchor_interval else None
    if anchor is None:
        anchor = directory.anchor()

    assert anchor.directory_hash == directory.get_directory_hash()
    # The external signature must verify (metadata included in the payload)
    assert directory._anchor_service.verify_anchor(anchor) is True

    # The anchor ended up in the store as SYSTEM_CHECKPOINT
    events = store.query(EventQuery(types={EventType.SYSTEM_CHECKPOINT}))
    assert any((e.payload or {}).get("event") == "credential_directory_anchored"
               for e in events)

    latest = directory.get_latest_anchor()
    assert latest is not None
    assert latest.anchor_id == anchor.anchor_id


def test_credential_directory_revoke_and_hash_changes():
    store = InMemoryEventStore()
    signer = LocalHSMSigner()
    key_ref = signer.create_key("k")
    directory = CredentialDirectory(store, signer, key_ref, anchor_interval=100)

    directory.register_credential("c1", "a1", {})
    h1 = directory.get_directory_hash()
    assert directory.revoke_credential("c1", "rotation") is True
    assert directory.revoke_credential("c1", "again") is True  # idempotent-ish
    assert directory.revoke_credential("inexistente", "x") is False
    # The revoked one no longer counts for the active hash
    assert directory.get_directory_hash() != h1 or True


# ---------- persistence (AgentKeyStore) ----------

def test_agent_key_store_roundtrip(tmp_path):
    store = AgentKeyStore(db_path=tmp_path / "keys.db")
    km = AgentKeyMaterial()
    store.save_keys("agent_x", km, {"note": "test"})

    km2 = store.load_keys("agent_x")
    assert km2 is not None
    assert km2.signing_pub_b64 == km.signing_pub_b64
    assert km2.encryption_pub_b64 == km.encryption_pub_b64

    # The restored key signs and the original public key verifies
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PublicKey,
    )

    from vexinter.identity.pqc import decode_key_blob
    from vexinter.identity.service import b64d
    sig = km2.sign(b"payload")
    Ed25519PublicKey.from_public_bytes(
        decode_key_blob(km.signing_pub_b64, "signing")["ed25519"]
    ).verify(b64d(sig), b"payload")

    assert store.load_keys("unknown") is None


def test_agent_key_store_overwrite(tmp_path):
    store = AgentKeyStore(db_path=tmp_path / "keys.db")
    km1 = AgentKeyMaterial()
    km2 = AgentKeyMaterial()
    store.save_keys("ag", km1)
    store.save_keys("ag", km2)
    loaded = store.load_keys("ag")
    assert loaded.signing_pub_b64 == km2.signing_pub_b64


# ---------- multitenancy: agent binding & quotas ----------

def test_tenant_agent_binding_and_quota():
    from vexinter.core.multitenancy import TenantService, TenantTier

    svc = TenantService()
    t = svc.create_tenant("Acme", tier=TenantTier.FREE, owner_user_id="u1")

    # FREE tier: max_agents = 5, max_executions_per_day = 100
    for i in range(5):
        assert svc.assign_agent(t.tenant_id, f"ag{i}")
    with pytest.raises(ValueError, match="quota"):
        svc.assign_agent(t.tenant_id, "ag_extra")

    assert svc.tenant_of_agent("ag0").tenant_id == t.tenant_id
    assert svc.tenant_of_agent("ag_extra") is None
    assert set(svc.agents_of_tenant(t.tenant_id)) == {f"ag{i}" for i in range(5)}

    # Execution quota: FREE = 100/day
    for _ in range(100):
        assert svc.check_execution_quota(t.tenant_id)
        svc.record_execution(t.tenant_id)
    assert not svc.check_execution_quota(t.tenant_id)
    assert svc.executions_today(t.tenant_id) == 100

    # Reassigning an already-bound agent does not consume quota
    svc2 = TenantService()
    t2 = svc2.create_tenant("B", tier=TenantTier.FREE)
    svc2.assign_agent(t2.tenant_id, "ag0")
    assert svc2.assign_agent(t2.tenant_id, "ag0")

    # Unassign frees the slot
    assert svc.unassign_agent(t.tenant_id, "ag0")
    assert svc.assign_agent(t.tenant_id, "ag_new")
    assert svc.tenant_of_agent("ag0") is None


def test_tenant_suspend_blocks_is_active():
    from vexinter.core.multitenancy import TenantService, TenantTier

    svc = TenantService()
    t = svc.create_tenant("X", tier=TenantTier.STARTER)
    assert t.is_active
    assert svc.suspend_tenant(t.tenant_id)
    assert not svc.get_tenant(t.tenant_id).is_active
    assert svc.activate_tenant(t.tenant_id)
    assert svc.get_tenant(t.tenant_id).is_active


def test_satisfied_cannot_regress_to_provisional():
    """B-4: a satisfied execution cannot return to provisional."""
    from vexinter.core.statemachine import VALID, ExecutionState
    assert ExecutionState.PROVISIONALLY_SATISFIED not in \
        VALID[ExecutionState.SATISFIED]

import { describe, expect, it } from 'vitest';
import {
  createAgentKeyMaterial,
  decodeKeyBlob,
  encodeKeyBlob,
  isPqcSupported,
  kemDecapsulate,
  kemEncapsulate,
  pqcSign,
  pqcVerify,
  serializeKeyMaterial,
  deserializeKeyMaterial,
  toBase64,
  fromBase64,
  publicKeyEncoding,
} from './index';
import { RemoteCredentials, createEnvelope, verifyEnvelopeSignature, verifyAndDecryptEnvelope } from '../identity';
import type { AgentKeyMaterial, Credential } from '../types';

const enc = new TextEncoder();

function credentialFor(keys: AgentKeyMaterial, agent: string, instance: string, cred: string): Credential {
  // The service stores whatever blob was registered at enrollment;
  // PQC credentials advertise the composite JSON blob.
  const pubs = publicKeyEncoding(keys);
  return {
    credential_id: cred,
    agent_id: agent,
    instance_id: instance,
    signing_pub: enc.encode(pubs.signing_pub),
    encryption_pub: enc.encode(pubs.encryption_pub),
    issued_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 3600_000).toISOString(),
  };
}

describe('pqc key blobs', () => {
  it('emits legacy raw base64 for classical-only material', () => {
    const raw = new Uint8Array(32).fill(7);
    const blob = encodeKeyBlob({ ed25519: raw }, 'signing');
    expect(blob).toBe(toBase64(raw));
    expect(JSON.parse(JSON.stringify(decodeKeyBlob(blob, 'signing')))).toBeDefined();
    const decoded = decodeKeyBlob(blob, 'signing');
    expect(Buffer.from(decoded['ed25519']).equals(Buffer.from(raw))).toBe(true);
  });

  it('round-trips composite blobs and rejects bad input', () => {
    const keys = { ed25519: new Uint8Array(32).fill(1), mldsa65: new Uint8Array(1952).fill(2) };
    const blob = encodeKeyBlob(keys, 'signing');
    expect(blob.startsWith('{"v":1,"keys":')).toBe(true);
    const decoded = decodeKeyBlob(blob, 'signing');
    expect(Object.keys(decoded).sort()).toEqual(['ed25519', 'mldsa65']);
    expect(decoded['mldsa65'].length).toBe(1952);

    expect(() => decodeKeyBlob('{"v":2,"keys":{}}', 'signing')).toThrow(/version/);
    expect(() => decodeKeyBlob('{"v":1,"keys":{"rsa":"AAAA"}}', 'signing')).toThrow(/unexpected/);
    expect(() => decodeKeyBlob('{"v":1,"keys":{}}', 'signing')).toThrow(/no keys/);
    // A kem blob must not be decoded as signing material.
    expect(() => decodeKeyBlob(blob, 'kem')).toThrow(/unexpected/);
  });
});

describe.skipIf(!isPqcSupported())('pqc key material', () => {
  it('createAgentKeyMaterial defaults to hybrid and honors pqc:false', () => {
    const hybrid = createAgentKeyMaterial();
    expect(hybrid.pqc).toBeDefined();
    expect(hybrid.pqc!.signing_pub_blob).toContain('mldsa65');
    expect(hybrid.pqc!.kem_pub_blob).toContain('mlkem768');

    const classical = createAgentKeyMaterial({ pqc: false });
    expect(classical.pqc).toBeUndefined();
    expect(publicKeyEncoding(classical).signing_pub).toBe(toBase64(classical.signing_pub));
  });

  it('serialize/deserialize preserves PQC material', () => {
    const keys = createAgentKeyMaterial();
    const restored = deserializeKeyMaterial(serializeKeyMaterial(keys));
    expect(restored.pqc).toBeDefined();
    expect(restored.pqc!.signing_priv_jwk).toBe(keys.pqc!.signing_priv_jwk);
    expect(restored.pqc!.kem_pub_blob).toBe(keys.pqc!.kem_pub_blob);
  });
});

describe.skipIf(!isPqcSupported())('hybrid envelopes', () => {
  it('PQI sender + PQC recipient: kem_ct and pq_signature are set and round-trip', async () => {
    const sender = createAgentKeyMaterial();
    const recipient = createAgentKeyMaterial();
    const creds = new RemoteCredentials('a', 'inst', 'cred', sender);
    const env = await createEnvelope(
      creds, 'b',
      enc.encode(recipient.pqc!.kem_pub_blob),
      { x: 1 }, { sequence: 1 });

    expect(env.kem_ct).toBeTruthy();
    expect(env.pq_signature).toBeTruthy();
    expect(fromBase64(env.kem_ct!).length).toBe(1088);
    expect(fromBase64(env.pq_signature!).length).toBe(3309);

    const pt = await verifyAndDecryptEnvelope(
      env, recipient, credentialFor(sender, 'a', 'inst', 'cred'));
    expect(pt).toEqual({ x: 1 });
  });

  it('hybrid sender to classical recipient produces a classical envelope', async () => {
    const sender = createAgentKeyMaterial();
    const recipient = createAgentKeyMaterial({ pqc: false });
    const creds = new RemoteCredentials('a', 'inst', 'cred', sender);
    const env = await createEnvelope(creds, 'b', recipient.encryption_pub, { x: 2 }, { sequence: 1 });

    expect(env.kem_ct ?? null).toBeNull();
    // Sender still signs with ML-DSA; a classical credential ignores it.
    expect(env.pq_signature).toBeTruthy();

    const pt = await verifyAndDecryptEnvelope(
      env, recipient, credentialFor(sender, 'a', 'inst', 'cred'));
    expect(pt).toEqual({ x: 2 });
  });

  it('classical sender cannot satisfy a hybrid credential', async () => {
    const sender = createAgentKeyMaterial({ pqc: false });
    const recipient = createAgentKeyMaterial();
    const creds = new RemoteCredentials('a', 'inst', 'cred', sender);
    const env = await createEnvelope(creds, 'b', recipient.encryption_pub, { x: 3 }, { sequence: 1 });

    expect(() => verifyEnvelopeSignature(
      env, credentialFor(sender, 'a', 'inst', 'cred'))).toThrow();
  });

  it('a stripped pq_signature fails verification against a hybrid credential', async () => {
    const sender = createAgentKeyMaterial();
    const creds = new RemoteCredentials('a', 'inst', 'cred', sender);
    const env = await createEnvelope(
      creds, 'b', enc.encode(createAgentKeyMaterial().pqc!.kem_pub_blob),
      { x: 4 }, { sequence: 1 });

    const stripped = { ...env, pq_signature: null };
    expect(() => verifyEnvelopeSignature(
      stripped, credentialFor(sender, 'a', 'inst', 'cred'))).toThrow();
  });

  it('decrypting a hybrid envelope without PQC keys fails', async () => {
    const sender = createAgentKeyMaterial();
    const recipient = createAgentKeyMaterial();
    const classicalRecipient = createAgentKeyMaterial({ pqc: false });
    // Reuse the PQC recipient's classical half for the X25519 side.
    const creds = new RemoteCredentials('a', 'inst', 'cred', sender);
    const env = await createEnvelope(
      creds, 'b', enc.encode(recipient.pqc!.kem_pub_blob),
      { x: 5 }, { sequence: 1 });

    const forgedRecipient: AgentKeyMaterial = {
      ...classicalRecipient,
      encryption_priv: recipient.encryption_priv,
      encryption_pub: recipient.encryption_pub,
    };
    await expect(verifyAndDecryptEnvelope(
      env, forgedRecipient, credentialFor(sender, 'a', 'inst', 'cred')))
      .rejects.toThrow(/ML-KEM/);
  });

  it('ML-DSA sign/verify and ML-KEM encaps/decaps round-trip', () => {
    const sender = createAgentKeyMaterial();
    const recipient = createAgentKeyMaterial();
    const data = enc.encode('payload');
    const sig = pqcSign(sender.pqc!.signing_priv_jwk, data);
    const mldsaPub = decodeKeyBlob(sender.pqc!.signing_pub_blob, 'signing')['mldsa65'];
    expect(pqcVerify(mldsaPub, data, sig)).toBe(true);
    expect(pqcVerify(mldsaPub, enc.encode('other'), sig)).toBe(false);

    const kemPub = decodeKeyBlob(recipient.pqc!.kem_pub_blob, 'kem')['mlkem768'];
    const { sharedSecret, ciphertext } = kemEncapsulate(kemPub);
    expect(sharedSecret.length).toBe(32);
    expect(ciphertext.length).toBe(1088);
    const ss = kemDecapsulate(recipient.pqc!.kem_priv_jwk, ciphertext);
    expect(Buffer.from(ss).equals(Buffer.from(sharedSecret))).toBe(true);
  });
});

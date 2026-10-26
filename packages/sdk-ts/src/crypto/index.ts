/**
 * Cryptographic utilities for Vexinter TypeScript SDK
 * Uses @noble/ed25519 and @noble/hashes for Ed25519 and SHA-256
 */

import * as ed25519 from '@noble/ed25519';
import { sha256 } from '@noble/hashes/sha256';
import { sha512 } from '@noble/hashes/sha512';
import { randomBytes, randomUUID } from 'node:crypto';
import {
  VexinterError,
  RejectionError,
  RemoteError,
  type RejectionReason,
  type AgentKeyMaterial,
  type Credential,
  type Envelope,
  type EnvelopeHeader,
  type Rejection,
  type MessageAck
} from '../types';

// Setup sha512Sync for @noble/ed25519
ed25519.etc.sha512Sync = (...m: Uint8Array[]) => sha512(ed25519.etc.concatBytes(...m));

// Re-export error classes (defined in types) - as values
export { VexinterError, RejectionError, RemoteError };
export type { RejectionReason, AgentKeyMaterial, Credential, Envelope, EnvelopeHeader, Rejection, MessageAck };

// Export crypto namespace for convenience
export const crypto = {
  randomUUID,
  deriveSuccessorKeyPair: async (
    currentSigningPriv: Uint8Array,
    currentEncryptionPriv: Uint8Array
  ): Promise<{ signing: { privateKey: Uint8Array; publicKey: Uint8Array }; encryption: { privateKey: Uint8Array; publicKey: Uint8Array } }> => {
    const encoder = new TextEncoder();
    const context = encoder.encode('vexinter:rotate:v1');

    // Derive new signing key
    const signingKeyMaterial = await globalThis.crypto.subtle.importKey(
      'raw',
      currentSigningPriv,
      { name: 'HMAC', hash: 'SHA-256' },
      false,
      ['sign']
    );
    const newSigningPriv = new Uint8Array(await globalThis.crypto.subtle.sign('HMAC', signingKeyMaterial, context));
    const newSigningPub = ed25519.getPublicKey(newSigningPriv);

    // Derive new encryption key
    const encryptionKeyMaterial = await globalThis.crypto.subtle.importKey(
      'raw',
      currentEncryptionPriv,
      { name: 'HMAC', hash: 'SHA-256' },
      false,
      ['sign']
    );
    const newEncryptionPriv = new Uint8Array(await globalThis.crypto.subtle.sign('HMAC', encryptionKeyMaterial, context));
    const newEncryptionPub = ed25519.getPublicKey(newEncryptionPriv);

    return {
      signing: { privateKey: newSigningPriv, publicKey: newSigningPub },
      encryption: { privateKey: newEncryptionPriv, publicKey: newEncryptionPub }
    };
  }
};

export const GENESIS = new Uint8Array(32).fill(0);

/**
 * Canonical JSON serialization (matching Python's canonical_json)
 * - Sorts keys alphabetically
 * - No whitespace
 * - UTF-8 encoding
 * - Numbers serialized without trailing zeros
 * - Null, true, false as literals
 */
export function canonicalJson(value: unknown): string {
  if (value === null) return 'null';
  if (value === undefined) throw new Error('undefined is not valid in canonical JSON');
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) throw new Error('Non-finite numbers not allowed');
    return String(value);
  }
  if (typeof value === 'boolean') return value ? 'true' : 'false';
  if (Array.isArray(value)) {
    return '[' + value.map(canonicalJson).join(',') + ']';
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([k, v]) => `${JSON.stringify(k)}:${canonicalJson(v)}`);
    return '{' + entries.join(',') + '}';
  }
  throw new Error(`Unsupported type: ${typeof value}`);
}

/**
 * SHA-256 hash as hex string
 */
export function sha256Hex(data: Uint8Array | string): string {
  const bytes = typeof data === 'string' ? new TextEncoder().encode(data) : data;
  return Buffer.from(sha256(bytes)).toString('hex');
}

/**
 * SHA-256 hash as bytes
 */
export function sha256Bytes(data: Uint8Array | string): Uint8Array {
  const bytes = typeof data === 'string' ? new TextEncoder().encode(data) : data;
  return sha256(bytes);
}

/**
 * Generate a new Ed25519 key pair for signing
 */
export function generateSigningKeyPair(): { privateKey: Uint8Array; publicKey: Uint8Array } {
  const privateKey = ed25519.utils.randomPrivateKey();
  const publicKey = ed25519.getPublicKey(privateKey);
  return { privateKey, publicKey };
}

/**
 * Generate a new X25519 key pair for encryption (using Ed25519 keys converted)
 * Note: In production, use proper X25519. Here we derive from Ed25519 for simplicity.
 * For real E2E encryption, use @noble/curves/x25519
 */
export function generateEncryptionKeyPair(): { privateKey: Uint8Array; publicKey: Uint8Array } {
  const privateKey = ed25519.utils.randomPrivateKey();
  const publicKey = ed25519.getPublicKey(privateKey);
  return { privateKey, publicKey };
}

/**
 * Sign a message with Ed25519 private key
 */
export function sign(privateKey: Uint8Array, message: Uint8Array): Uint8Array {
  return ed25519.sign(message, privateKey);
}

/**
 * Verify an Ed25519 signature
 */
export function verify(publicKey: Uint8Array, message: Uint8Array, signature: Uint8Array): boolean {
  try {
    return ed25519.verify(signature, message, publicKey);
  } catch {
    return false;
  }
}

/**
 * Derive a successor key pair from current key material (key rotation)
 * Uses HKDF-like derivation: new_priv = HMAC-SHA256(old_priv, "vexinter:rotate:v1")
 */
export async function deriveSuccessorKeyPair(
  currentSigningPriv: Uint8Array,
  currentEncryptionPriv: Uint8Array
): Promise<{ signing: { privateKey: Uint8Array; publicKey: Uint8Array }; encryption: { privateKey: Uint8Array; publicKey: Uint8Array } }> {
  const encoder = new TextEncoder();
  const context = encoder.encode('vexinter:rotate:v1');

  // Derive new signing key
  const signingKeyMaterial = await globalThis.crypto.subtle.importKey(
    'raw',
    currentSigningPriv,
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign']
  );
  const newSigningPriv = new Uint8Array(await globalThis.crypto.subtle.sign('HMAC', signingKeyMaterial, context));
  const newSigningPub = ed25519.getPublicKey(newSigningPriv);

  // Derive new encryption key
  const encryptionKeyMaterial = await globalThis.crypto.subtle.importKey(
    'raw',
    currentEncryptionPriv,
    { name: 'HMAC', hash: 'SHA-256' },
    false,
    ['sign']
  );
  const newEncryptionPriv = new Uint8Array(await globalThis.crypto.subtle.sign('HMAC', encryptionKeyMaterial, context));
  const newEncryptionPub = ed25519.getPublicKey(newEncryptionPriv);

  return {
    signing: { privateKey: newSigningPriv, publicKey: newSigningPub },
    encryption: { privateKey: newEncryptionPriv, publicKey: newEncryptionPub }
  };
}

let lastSeq = 0n;

/**
 * Generate a unique sequence number for anti-replay
 * Combines timestamp (high bits) with random bits (low bits)
 */
export function generateSequence(): bigint {
  const ts = BigInt(Date.now()) << 20n;
  const random = BigInt('0x' + randomBytes(3).toString('hex'));
  let seq = ts | random;
  if (seq <= lastSeq) {
    seq = lastSeq + 1n;
  }
  lastSeq = seq;
  return seq;
}

/**
 * Generate a unique idempotency key
 */
export function generateIdempotencyKey(): string {
  return randomBytes(16).toString('hex');
}

/**
 * Convert Uint8Array to base64 string (standard, no padding)
 */
export function toBase64(bytes: Uint8Array): string {
  return Buffer.from(bytes).toString('base64').replace(/=/g, '').replace(/\+/g, '-').replace(/\//g, '_');
}

/**
 * Convert base64 string (URL-safe) to Uint8Array
 */
export function fromBase64(b64: string): Uint8Array {
  // Add padding back
  const padded = b64.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((b64.length + 3) % 4);
  return new Uint8Array(Buffer.from(padded, 'base64'));
}

/**
 * Create a new AgentKeyMaterial with fresh keys
 */
export function createAgentKeyMaterial(): AgentKeyMaterial {
  const { privateKey: signing_priv, publicKey: signing_pub } = generateSigningKeyPair();
  const { privateKey: encryption_priv, publicKey: encryption_pub } = generateEncryptionKeyPair();

  return {
    signing_priv,
    signing_pub,
    encryption_priv,
    encryption_pub
  };
}

/**
 * Serialize AgentKeyMaterial for storage/transmission
 */
export function serializeKeyMaterial(keys: AgentKeyMaterial): string {
  return JSON.stringify({
    signing_priv: toBase64(keys.signing_priv),
    signing_pub: toBase64(keys.signing_pub),
    encryption_priv: toBase64(keys.encryption_priv),
    encryption_pub: toBase64(keys.encryption_pub),
    credential_id: keys.credential_id,
    instance_id: keys.instance_id,
    agent_id: keys.agent_id,
    expires_at: keys.expires_at
  });
}

/**
 * Deserialize AgentKeyMaterial from storage/transmission
 */
export function deserializeKeyMaterial(json: string): AgentKeyMaterial {
  const data = JSON.parse(json);
  return {
    signing_priv: fromBase64(data.signing_priv),
    signing_pub: fromBase64(data.signing_pub),
    encryption_priv: fromBase64(data.encryption_priv),
    encryption_pub: fromBase64(data.encryption_pub),
    credential_id: data.credential_id,
    instance_id: data.instance_id,
    agent_id: data.agent_id,
    expires_at: data.expires_at
  };
}

/**
 * Hash a payload for event recording (matching Python's hash_payload)
 */
export function hashPayload(payload: unknown): string {
  return sha256Hex(canonicalJson(payload));
}

/**
 * Compute the chain hash for an event (matching Python's this_hash computation)
 * this_hash = sha256(prev_hash + payload_hash + canonical_json(rest_of_event))
 */
export function computeEventHash(
  prevHash: string,
  payloadHash: string,
  eventData: Record<string, unknown>
): string {
  // Remove hash fields from event data for canonicalization
  const { prev_hash, this_hash, payload_hash, signature, ...rest } = eventData;
  const canonicalRest = canonicalJson(rest);
  return sha256Hex(prevHash + payloadHash + canonicalRest);
}

/**
 * Constant-time comparison for secrets (tokens, signatures)
 */
export function constantTimeEqual(a: Uint8Array | string, b: Uint8Array | string): boolean {
  const aa = typeof a === 'string' ? new TextEncoder().encode(a) : a;
  const bb = typeof b === 'string' ? new TextEncoder().encode(b) : b;

  if (aa.length !== bb.length) return false;

  let result = 0;
  for (let i = 0; i < aa.length; i++) {
    result |= aa[i] ^ bb[i];
  }
  return result === 0;
}
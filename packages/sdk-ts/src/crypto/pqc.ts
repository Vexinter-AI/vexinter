/**
 * Post-quantum crypto for the Vexinter TypeScript SDK.
 *
 * Byte-for-byte parity with vexinter/identity/pqc.py:
 * - Key blobs: legacy raw base64 of a single classical key, or the
 *   versioned JSON form {"v":1,"keys":{"ed25519":"<b64>","mldsa65":"<b64>"}}.
 *   encodeKeyBlob emits the legacy form for classical-only material so
 *   older service versions keep reading it.
 * - Algorithms: ed25519 + mldsa65 for signing, x25519 + mlkem768 for
 *   key establishment. ML-DSA-65/ML-KEM-768 come from node:crypto
 *   (OpenSSL 3.5+), which requires a recent Node.js; isPqcSupported()
 *   reports availability so callers can opt out explicitly.
 */

import {
  createPrivateKey,
  createPublicKey,
  generateKeyPairSync,
  sign as nodeSign,
  verify as nodeVerify,
  type KeyObject,
} from 'node:crypto';
import * as nodeCrypto from 'node:crypto';

// @types/node lags the PQC key types: ml-dsa-65/ml-kem-768 and the
// encapsulate/decapsulate helpers exist at runtime on OpenSSL 3.5+
// Node.js but are not in the v22 type declarations. Access them through
// a narrow typed view; isPqcSupported() gates every use.
interface KemResult { sharedKey: Uint8Array; ciphertext: Uint8Array }
const kemCrypto = nodeCrypto as unknown as {
  encapsulate?: (key: KeyObject) => KemResult;
  decapsulate?: (key: KeyObject, ciphertext: Uint8Array) => Uint8Array;
};
const encapsulateFn = kemCrypto.encapsulate;
const decapsulateFn = kemCrypto.decapsulate;

function generatePqcKeyPair(type: 'ml-dsa-65' | 'ml-kem-768'): { publicKey: KeyObject; privateKey: KeyObject } {
  return (generateKeyPairSync as unknown as (t: string) => { publicKey: KeyObject; privateKey: KeyObject })(type);
}

export const KEY_BLOB_VERSION = 1;
export const SIGNING_ALGS = ['ed25519', 'mldsa65'] as const;
export const KEM_ALGS = ['x25519', 'mlkem768'] as const;
export type SigningAlg = (typeof SIGNING_ALGS)[number];
export type KemAlg = (typeof KEM_ALGS)[number];
export type KeyGroup = 'signing' | 'kem';

const ALG_GROUPS: Record<KeyGroup, readonly string[]> = {
  signing: SIGNING_ALGS,
  kem: KEM_ALGS,
};

const ML_DSA_65_JWK_ALG = 'ML-DSA-65';
const ML_KEM_768_JWK_ALG = 'ML-KEM-768';

let _supported: boolean | null = null;

/** True when this Node.js exposes ML-DSA-65/ML-KEM-768 (OpenSSL 3.5+). */
export function isPqcSupported(): boolean {
  if (_supported !== null) return _supported;
  try {
    generatePqcKeyPair('ml-dsa-65');
    generatePqcKeyPair('ml-kem-768');
    _supported = typeof encapsulateFn === 'function' && typeof decapsulateFn === 'function';
  } catch {
    _supported = false;
  }
  return _supported;
}

function assertPqc(): void {
  if (!isPqcSupported()) {
    throw new Error(
      'Post-quantum keys require a Node.js with ML-DSA-65/ML-KEM-768 ' +
      '(OpenSSL 3.5+, Node 24+). Pass { pqc: false } to use classical keys only.'
    );
  }
}

// ---------------------------------------------------------------------------
// Key blob codecs (parity with pqc.py)
// ---------------------------------------------------------------------------

export function isKeyBlob(value: string): boolean {
  return typeof value === 'string' && value.trimStart().startsWith('{');
}

function bytesToB64(b: Uint8Array): string {
  return Buffer.from(b).toString('base64');
}

function b64ToBytes(s: string): Uint8Array {
  return new Uint8Array(Buffer.from(s, 'base64'));
}

/**
 * Decodes a public or private key blob into {alg: raw key bytes}.
 * `input` may be the blob JSON text or its UTF-8 bytes; raw classical
 * keys are 32 raw bytes and never start with '{'.
 */
export function decodeKeyBlob(input: string | Uint8Array, group: KeyGroup): Record<string, Uint8Array> {
  const allowed = new Set(ALG_GROUPS[group]);
  const text = typeof input === 'string' ? input : new TextDecoder().decode(input);
  if (isKeyBlob(text)) {
    let doc: { v?: number; keys?: Record<string, string> };
    try {
      doc = JSON.parse(text) as { v?: number; keys?: Record<string, string> };
    } catch (e) {
      throw new Error(`malformed key blob: ${(e as Error).message}`);
    }
    if (doc.v !== KEY_BLOB_VERSION || typeof doc.keys !== 'object' || doc.keys === null) {
      throw new Error('unsupported key blob version');
    }
    const keys = doc.keys;
    const unknown = Object.keys(keys).filter((k) => !allowed.has(k));
    if (unknown.length) {
      throw new Error(`unexpected algorithms: ${unknown.sort().join(',')}`);
    }
    if (Object.keys(keys).length === 0) {
      throw new Error('key blob carries no keys');
    }
    const out: Record<string, Uint8Array> = {};
    for (const [alg, raw] of Object.entries(keys)) out[alg] = b64ToBytes(raw);
    return out;
  }
  // Legacy raw base64 (or raw bytes for the classical group head).
  const legacyAlg = ALG_GROUPS[group][0];
  const raw = typeof input === 'string' ? b64ToBytes(input) : input;
  return { [legacyAlg]: raw };
}

/**
 * Encodes {alg: raw key bytes} as a key blob. Emits the legacy raw
 * base64 form when the set is exactly the single classical algorithm.
 */
export function encodeKeyBlob(keys: Record<string, Uint8Array>, group: KeyGroup): string {
  const legacyAlg = ALG_GROUPS[group][0];
  const algs = Object.keys(keys);
  if (algs.length === 1 && algs[0] === legacyAlg) {
    return bytesToB64(keys[legacyAlg]);
  }
  const sorted: Record<string, string> = {};
  for (const alg of algs.sort()) sorted[alg] = bytesToB64(keys[alg]);
  return JSON.stringify({ v: KEY_BLOB_VERSION, keys: sorted });
}

// ---------------------------------------------------------------------------
// PQC primitives via node:crypto (ML-DSA-65 / ML-KEM-768)
// ---------------------------------------------------------------------------

function b64urlEncode(b: Uint8Array): string {
  return Buffer.from(b).toString('base64url');
}

function b64urlDecode(s: string): Uint8Array {
  return new Uint8Array(Buffer.from(s, 'base64url'));
}

/** Builds a JWK public key object for a PQC algorithm from raw bytes. */
export function rawToPqcJwk(alg: 'mldsa65' | 'mlkem768', raw: Uint8Array): Record<string, string> {
  const jwkAlg = alg === 'mldsa65' ? ML_DSA_65_JWK_ALG : ML_KEM_768_JWK_ALG;
  return { kty: 'AKP', alg: jwkAlg, pub: b64urlEncode(raw) };
}

function jwkToKeyObject(jwk: Record<string, unknown>, type: 'private' | 'public'): KeyObject {
  return type === 'private'
    ? createPrivateKey({ key: jwk as never, format: 'jwk' })
    : createPublicKey({ key: jwk as never, format: 'jwk' });
}

export interface PqcSigningKeys {
  privJwk: string;
  pubRaw: Uint8Array;
}

export interface PqcKemKeys {
  privJwk: string;
  pubRaw: Uint8Array;
}

/** Generates an ML-DSA-65 key pair; private key as JWK JSON. */
export function generatePqcSigningKeys(): PqcSigningKeys {
  assertPqc();
  const { publicKey, privateKey } = generatePqcKeyPair('ml-dsa-65');
  const privJwk = JSON.stringify(privateKey.export({ format: 'jwk' }));
  const pubJwk = publicKey.export({ format: 'jwk' }) as { pub: string };
  return { privJwk, pubRaw: b64urlDecode(pubJwk.pub) };
}

/** Generates an ML-KEM-768 key pair; private key as JWK JSON. */
export function generatePqcKemKeys(): PqcKemKeys {
  assertPqc();
  const { publicKey, privateKey } = generatePqcKeyPair('ml-kem-768');
  const privJwk = JSON.stringify(privateKey.export({ format: 'jwk' }));
  const pubJwk = publicKey.export({ format: 'jwk' }) as { pub: string };
  return { privJwk, pubRaw: b64urlDecode(pubJwk.pub) };
}

/** ML-DSA-65 signature over `data`. */
export function pqcSign(privJwkJson: string, data: Uint8Array): Uint8Array {
  const key = jwkToKeyObject(JSON.parse(privJwkJson) as Record<string, unknown>, 'private');
  return new Uint8Array(nodeSign(null, Buffer.from(data), key));
}

/** ML-DSA-65 verification; returns false instead of throwing. */
export function pqcVerify(pubRaw: Uint8Array, data: Uint8Array, signature: Uint8Array): boolean {
  try {
    const key = jwkToKeyObject(rawToPqcJwk('mldsa65', pubRaw), 'public');
    return nodeVerify(null, Buffer.from(data), key, Buffer.from(signature));
  } catch {
    return false;
  }
}

/** ML-KEM-768 encapsulation against a raw public key. Returns
 * [sharedSecret(32B), ciphertext(1088B)] like Python's encapsulate(). */
export function kemEncapsulate(pubRaw: Uint8Array): { sharedSecret: Uint8Array; ciphertext: Uint8Array } {
  const key = jwkToKeyObject(rawToPqcJwk('mlkem768', pubRaw), 'public');
  const r = encapsulateFn!(key);
  return {
    sharedSecret: new Uint8Array(r.sharedKey),
    ciphertext: new Uint8Array(r.ciphertext),
  };
}

/** ML-KEM-768 decapsulation with a private JWK. */
export function kemDecapsulate(privJwkJson: string, ciphertext: Uint8Array): Uint8Array {
  const key = jwkToKeyObject(JSON.parse(privJwkJson) as Record<string, unknown>, 'private');
  return new Uint8Array(decapsulateFn!(key, Buffer.from(ciphertext)));
}

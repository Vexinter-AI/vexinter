/**
 * Identity and secure messaging for Vexinter TypeScript SDK
 * Handles credentials, envelopes, encryption, and verification
 */

import {
  canonicalJson,
  sha256Hex,
  sha256Bytes,
  sign,
  verify,
  toBase64,
  fromBase64,
  constantTimeEqual,
  generateSequence,
  deriveSuccessorKeyPair,
  crypto,
  type AgentKeyMaterial,
  type Credential,
  type Envelope,
  type EnvelopeHeader,
  type Rejection,
  type RejectionReason,
  type MessageAck
} from '../crypto';

/**
 * RemoteCredentials wraps AgentKeyMaterial with credential metadata
 * This is the main credentials class used throughout the SDK
 */
export class RemoteCredentials {
  public readonly agent_id: string;
  public readonly instance_id: string;
  public readonly credential_id: string;
  public readonly keys: AgentKeyMaterial;

  constructor(
    agent_id: string,
    instance_id: string,
    credential_id: string,
    keys: AgentKeyMaterial
  ) {
    this.agent_id = agent_id;
    this.instance_id = instance_id;
    this.credential_id = credential_id;
    this.keys = keys;
  }

  get signing_pub_b64(): string {
    return toBase64(this.keys.signing_pub);
  }

  get encryption_pub_b64(): string {
    return toBase64(this.keys.encryption_pub);
  }

  /**
   * Static helper for base64 encoding (used by runtime)
   */
  static toBase64(bytes: Uint8Array): string {
    return toBase64(bytes);
  }

  /**
   * Create a successor credential (key rotation)
   */
  async rotate(retentionSeconds: number = 900): Promise<RemoteCredentials> {
    const { signing, encryption } = await deriveSuccessorKeyPair(
      this.keys.signing_priv,
      this.keys.encryption_priv
    );

    const newKeys: AgentKeyMaterial = {
      signing_priv: signing.privateKey,
      signing_pub: signing.publicKey,
      encryption_priv: encryption.privateKey,
      encryption_pub: encryption.publicKey
    };

    // The actual credential rotation happens server-side
    // This just prepares the new key material
    return new RemoteCredentials(this.agent_id, this.instance_id, this.credential_id, newKeys);
  }
}

/**
 * Create an envelope for secure agent-to-agent messaging
 * §9.5: Sign then encrypt
 */
export async function createEnvelope(
  fromCreds: RemoteCredentials,
  toAgent: string,
  toEncryptionPub: Uint8Array,
  payload: unknown
): Promise<Envelope> {
  const messageId = crypto.randomUUID();
  const ts = new Date().toISOString();
  const seq = Number(generateSequence() & 0xffffffffn); // Lower 32 bits for sequence

  // Canonicalize payload
  const body = new TextEncoder().encode(canonicalJson(payload));
  const bodyHash = sha256Bytes(body);

  // Encrypt body with recipient's public key (X25519 + AEAD)
  // For now, we use a simplified approach - in production use @noble/curves/x25519 + chacha20poly1305
  const encryptedBody = await encryptForRecipient(body, toEncryptionPub, fromCreds.keys.encryption_priv);

  const header: EnvelopeHeader = {
    message_id: messageId,
    from_credential: fromCreds.credential_id,
    to_agent: toAgent,
    ts,
    seq,
    encryption_pub: toBase64(fromCreds.keys.encryption_pub)
  };

  // Sign the header + body_hash
  const signingMaterial = new TextEncoder().encode(
    canonicalJson({ header, body_hash: toBase64(bodyHash) })
  );
  const signature = sign(fromCreds.keys.signing_priv, signingMaterial);

  return {
    header,
    body: encryptedBody,
    body_hash: toBase64(bodyHash),
    signature: toBase64(signature)
  };
}

/**
 * Verify and decrypt an incoming envelope
 * §9.5: Verify signature, then decrypt
 */
export async function verifyAndDecryptEnvelope(
  envelope: Envelope,
  recipientKeys: AgentKeyMaterial,
  senderCredential: Credential
): Promise<unknown> {
  // 1. Verify the signature using sender's public signing key
  const signingMaterial = new TextEncoder().encode(
    canonicalJson({
      header: envelope.header,
      body_hash: envelope.body_hash
    })
  );

  const sigValid = verify(
    senderCredential.signing_pub,
    signingMaterial,
    fromBase64(envelope.signature)
  );

  if (!sigValid) {
    throw new Error('Invalid signature on envelope');
  }

  // 2. Verify body_hash matches decrypted content
  const decryptedBody = await decryptForRecipient(
    envelope.body,
    recipientKeys.encryption_priv,
    fromBase64(envelope.header.encryption_pub)
  );

  const computedBodyHash = sha256Bytes(decryptedBody);
  const expectedBodyHash = fromBase64(envelope.body_hash);

  if (!constantTimeEqual(computedBodyHash, expectedBodyHash)) {
    throw new Error('Body hash mismatch after decryption');
  }

  // 3. Parse and return payload
  return JSON.parse(new TextDecoder().decode(decryptedBody));
}

/**
 * Simplified encryption for recipient (placeholder for proper X25519 + AEAD)
 * In production, use proper hybrid encryption with @noble/curves
 */
async function encryptForRecipient(
  plaintext: Uint8Array,
  recipientPub: Uint8Array,
  senderPriv: Uint8Array
): Promise<Uint8Array> {
  // This is a simplified placeholder
  // Real implementation: ECDH with X25519 -> derive key -> ChaCha20-Poly1305
  const encoder = new TextEncoder();
  const data = encoder.encode(JSON.stringify({
    v: 1,
    payload: Buffer.from(plaintext).toString('base64')
  }));
  return data;
}

/**
 * Simplified decryption for recipient (placeholder)
 */
async function decryptForRecipient(
  ciphertext: Uint8Array,
  recipientPriv: Uint8Array,
  senderPub: Uint8Array
): Promise<Uint8Array> {
  // Placeholder - reverse of encryptForRecipient
  const parsed = JSON.parse(new TextDecoder().decode(ciphertext));
  return Buffer.from(parsed.payload, 'base64');
}

/**
 * Build the signed request headers for Vexinter API
 * §9.4: method|path|hash(body)|ts|seq signed with credential
 */
export function buildAuthHeaders(
  method: string,
  path: string,
  body: Uint8Array,
  credentials: RemoteCredentials,
  adminToken?: string
): Record<string, string> {
  const ts = Date.now() / 1000; // Unix timestamp in seconds
  const seq = generateSequence();
  const bodyHash = sha256Hex(body); // Use sha256Hex instead of sha256Bytes

  const material = `${method}|${path}|${bodyHash}|${ts}|${seq}`;
  const signature = sign(credentials.keys.signing_priv, new TextEncoder().encode(material));

  const headers: Record<string, string> = {
    'X-Vex-Credential': credentials.credential_id,
    'X-Vex-Timestamp': String(ts),
    'X-Vex-Sequence': seq.toString(),
    'X-Vex-Signature': toBase64(signature),
    'Content-Type': 'application/json'
  };

  if (adminToken) {
    headers['X-Vex-Admin'] = adminToken;
  }

  return headers;
}

/**
 * Verify an envelope using sender's public credential
 * Used by message recipients
 */
export function verifyEnvelope(
  envelope: Envelope,
  senderCredential: Credential
): void {
  const signingMaterial = new TextEncoder().encode(
    canonicalJson({
      header: envelope.header,
      body_hash: envelope.body_hash
    })
  );

  const sigValid = verify(
    senderCredential.signing_pub,
    signingMaterial,
    fromBase64(envelope.signature)
  );

  if (!sigValid) {
    const rejection: Rejection = {
      reason: 'INVALID_SIGNATURE',
      detail: 'Envelope signature verification failed'
    };
    throw new Error(`Envelope verification failed: ${rejection.reason}`);
  }
}

/**
 * Decrypt envelope body for recipient
 */
export async function decryptEnvelope(
  envelope: Envelope,
  recipientKeys: AgentKeyMaterial
): Promise<unknown> {
  const decryptedBody = await decryptForRecipient(
    envelope.body,
    recipientKeys.encryption_priv,
    fromBase64(envelope.header.encryption_pub)
  );

  const computedBodyHash = sha256Bytes(decryptedBody);
  const expectedBodyHash = fromBase64(envelope.body_hash);

  if (!constantTimeEqual(computedBodyHash, expectedBodyHash)) {
    const rejection: Rejection = {
      reason: 'TAMPERING',
      detail: 'Body hash does not match after decryption'
    };
    throw new Error(`Decryption verification failed: ${rejection.reason}`);
  }

  return JSON.parse(new TextDecoder().decode(decryptedBody));
}

/**
 * Create acknowledgment for received message
 */
export function createAck(envelope: Envelope): MessageAck {
  return {
    message_id: envelope.header.message_id,
    body_hash: envelope.body_hash,
    acked_at: new Date().toISOString()
  };
}
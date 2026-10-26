/**
 * AsyncRemoteRuntime - Main entry point for Vexinter TypeScript SDK
 * Provides both data plane (tasks) and control plane (admin) operations
 */

import { AsyncHttpClient } from './client';
import { AsyncRemoteTask } from './task';
import { RemoteCredentials, RemoteCredentials as RemoteCredentialsClass } from '../identity';
import type {
  AgentKeyMaterial,
  Credential,
  Envelope,
  Agent,
  Instance,
  RecoveryCase,
  VerdictResult,
  MetricsSnapshot,
  ChainAudit,
  TaskState
} from '../types';
import { VexinterError, crypto } from '../crypto';

export interface AsyncRemoteRuntimeConfig {
  endpoint: string;
  credentials?: RemoteCredentials;
  adminToken?: string;
  timeout?: number;
}

export class AsyncRemoteRuntime {
  public readonly http: AsyncHttpClient;
  public readonly endpoint: string;

  constructor(config: AsyncRemoteRuntimeConfig) {
    this.endpoint = config.endpoint;
    this.http = new AsyncHttpClient({
      endpoint: config.endpoint,
      credentials: config.credentials,
      adminToken: config.adminToken,
      timeout: config.timeout
    });
  }

  /**
   * Enter async context manager
   */
  async enter(): Promise<this> {
    return this;
  }

  /**
   * Exit async context manager
   */
  async exit(): Promise<void> {
    await this.close();
  }

  /**
   * Close the runtime and underlying HTTP client
   */
  async close(): Promise<void> {
    await this.http.close();
  }

  /**
   * Start a new supervised task
   */
  task(options: {
    agent: string;
    objective: string;
    condition: unknown;
    input?: Record<string, unknown>;
    snapshot?: unknown[];
    credentials?: RemoteCredentials;
  }): AsyncRemoteTask {
    return new AsyncRemoteTask(this, options);
  }

  // ============================================
  // CONTROL PLANE (Admin) - Identity Management
  // ============================================

  /**
   * Enroll a new agent
   */
  async enrollAgent(
    agentId: string,
    options: {
      displayName?: string;
      allowedTools?: string[];
      allowedRecipients?: string[];
    } = {}
  ): Promise<Agent> {
    return this.http.request<Agent>('POST', '/v1/identity/agents', {
      agent_id: agentId,
      display_name: options.displayName ?? '',
      allowed_tools: options.allowedTools?.sort() ?? null,
      allowed_recipients: options.allowedRecipients?.sort() ?? null
    }, { admin: true });
  }

  /**
   * Spawn a new instance for an agent
   */
  async spawnInstance(agentId: string): Promise<Instance> {
    return this.http.request<Instance>('POST', '/v1/identity/instances', {
      agent_id: agentId
    }, { admin: true });
  }

  /**
   * Issue a new credential for an instance
   */
  async issueCredential(instanceId: string, keys: AgentKeyMaterial): Promise<RemoteCredentials> {
    const response = await this.http.request<{
      agent_id: string;
      instance_id: string;
      credential_id: string;
    }>('POST', '/v1/identity/credentials', {
      instance_id: instanceId,
      signing_pub: RemoteCredentialsClass.toBase64(keys.signing_pub),
      encryption_pub: RemoteCredentialsClass.toBase64(keys.encryption_pub)
    }, { admin: true });

    return new RemoteCredentialsClass(
      response.agent_id,
      response.instance_id,
      response.credential_id,
      keys
    );
  }

  /**
   * Rotate credentials (create successor keys)
   */
  async rotateCredentials(
    credentials?: RemoteCredentials,
    retainSeconds: number = 900
  ): Promise<RemoteCredentials> {
    const creds = credentials ?? this.http['credentials'];
    if (!creds) {
      throw new VexinterError('No credentials available for rotation', 400, 'NO_CREDENTIALS');
    }

    // Generate successor keys locally
    const { signing, encryption } = await crypto.deriveSuccessorKeyPair(
      creds.keys.signing_priv,
      creds.keys.encryption_priv
    );

    const newKeys: AgentKeyMaterial = {
      signing_priv: signing.privateKey,
      signing_pub: signing.publicKey,
      encryption_priv: encryption.privateKey,
      encryption_pub: encryption.publicKey
    };

    const response = await this.http.request<{
      agent_id: string;
      instance_id: string;
      credential_id: string;
    }>('POST', '/v1/identity/credentials/rotate', {
      signing_pub: RemoteCredentialsClass.toBase64(newKeys.signing_pub),
      encryption_pub: RemoteCredentialsClass.toBase64(newKeys.encryption_pub)
    }, { credentials: creds });

    return new RemoteCredentialsClass(
      response.agent_id,
      response.instance_id,
      response.credential_id,
      newKeys
    );
  }

  /**
   * Revoke a credential
   */
  async revokeCredential(credentialId: string, reason: string = ''): Promise<void> {
    await this.http.request('DELETE', `/v1/identity/credentials/${credentialId}`, undefined, {
      admin: true,
      params: { reason }
    });
  }

  /**
   * List all agents
   */
  async listAgents(): Promise<Agent[]> {
    return this.http.request<Agent[]>('GET', '/v1/identity/agents', undefined, { admin: true });
  }

  /**
   * Get pending recovery cases
   */
  async pendingCases(): Promise<RecoveryCase[]> {
    return this.http.request<RecoveryCase[]>('GET', '/v1/cases', undefined, { admin: true });
  }

  /**
   * Decide on a recovery case
   */
  async decide(caseId: string, action: 'retry' | 'reverify' | 'compensate' | 'close', operator: string = 'operator'): Promise<VerdictResult | unknown> {
    return this.http.request('POST', `/v1/cases/${caseId}/decide`, {
      action,
      operator
    }, { admin: true });
  }

  /**
   * Run due followups
   */
  async runDueFollowups(): Promise<unknown> {
    return this.http.request('POST', '/v1/followups/run-due', undefined, { admin: true });
  }

  /**
   * Get metrics snapshot
   */
  async metrics(): Promise<MetricsSnapshot> {
    return this.http.request<MetricsSnapshot>('GET', '/v1/metrics', undefined, { admin: true });
  }

  /**
   * Take a checkpoint
   */
  async takeCheckpoint(): Promise<ChainAudit> {
    return this.http.request<ChainAudit>('POST', '/v1/checkpoints', undefined, { admin: true });
  }

  /**
   * Get admin task details
   */
  async adminTask(taskId: string): Promise<TaskState> {
    return this.http.request<TaskState>('GET', `/v1/admin/tasks/${taskId}`, undefined, { admin: true });
  }

  /**
   * Get encryption public key for an agent
   */
  async getEncryptionPub(agentId: string): Promise<string> {
    const response = await this.http.request<{ encryption_pub: string }>(
      'GET',
      '/v1/identity/key',
      undefined,
      { params: { agent: agentId } }
    );
    return response.encryption_pub;
  }

  /**
   * Get next message sequence number
   */
  async getMessageSequence(fromAgent: string, toAgent: string): Promise<number> {
    const response = await this.http.request<{ next: number }>(
      'GET',
      '/v1/messages/sequence',
      undefined,
      { params: { from_agent: fromAgent, to_agent: toAgent } }
    );
    return response.next;
  }

  /**
   * Send a message to another agent
   */
  async sendMessage(envelope: Envelope): Promise<void> {
    await this.http.request('POST', '/v1/messages', {
      envelope: envelope // Already serialized
    });
  }

  /**
   * Get inbox for credentials
   */
  async inbox(credentials?: RemoteCredentials): Promise<Envelope[]> {
    return this.http.request<Envelope[]>('GET', '/v1/messages/inbox', undefined, { credentials });
  }

  /**
   * Receive and verify all messages for an agent
   */
  async receiveAll(keys: AgentKeyMaterial, credentials?: RemoteCredentials): Promise<unknown[]> {
    const creds = credentials ?? this.http['credentials'];
    const envelopes = await this.inbox(creds);
    const results: unknown[] = [];

    for (const envelope of envelopes) {
      // Verify the envelope
      const senderCred = await this.getCredential(envelope.header.from_credential);
      this.verifyEnvelope(envelope, senderCred);

      // Decrypt
      const plaintext = await this.decryptEnvelope(envelope, keys);

      // Verify body hash
      const { sha256Bytes, fromBase64, constantTimeEqual } = await import('../crypto');
      const computedHash = sha256Bytes(new TextEncoder().encode(JSON.stringify(plaintext)));
      if (!constantTimeEqual(computedHash, fromBase64(envelope.body_hash))) {
        throw new VexinterError('Body hash mismatch after decryption', 422, 'TAMPERING');
      }

      // Acknowledge
      await this.http.request('POST', '/v1/messages/ack', {
        message_id: envelope.header.message_id,
        body_hash: envelope.body_hash
      });

      results.push(plaintext);
    }

    return results;
  }

  // Helper methods (private)

  private async getCredential(credentialId: string): Promise<Credential> {
    return this.http.request<Credential>('GET', `/v1/identity/credentials/${credentialId}/public`);
  }

  private async verifyEnvelope(envelope: Envelope, credential: Credential): Promise<void> {
    const { canonicalJson, verify, fromBase64 } = await import('../crypto');
    const material = new TextEncoder().encode(canonicalJson({
      header: envelope.header,
      body_hash: envelope.body_hash
    }));
    const valid = verify(credential.signing_pub, material, fromBase64(envelope.signature));
    if (!valid) {
      throw new VexinterError('Invalid envelope signature', 422, 'INVALID_SIGNATURE');
    }
  }

  private async decryptEnvelope(envelope: Envelope, keys: AgentKeyMaterial): Promise<unknown> {
    const { decryptEnvelope } = await import('../identity');
    return decryptEnvelope(envelope, keys);
  }
}
/**
 * HTTP Client for Vexinter API
 * Handles signed requests, retries, and error mapping
 */

import { buildAuthHeaders, type RemoteCredentials } from '../identity';
import {
  canonicalJson,
  generateIdempotencyKey,
  VexinterError,
  RejectionError,
  RemoteError,
  type RejectionReason
} from '../crypto';
import type { VerdictResult, RecoveryCase, CaseOption, Plan, ExecutionState, Event, ChainAudit, MemoryEpisode, MemoryBlock, MetricsSnapshot, TaskState, ExecutionGraph } from '../types';

export interface RemoteToolResult {
  ok: boolean;
  data?: unknown;
  error?: string;
  provenance: {
    tool: string;
    args: Record<string, unknown>;
    invocation_id: string;
    execution_id: string;
    ts: string;
    retried: boolean;
    replayed: boolean;
  };
  idempotency_key: string;
}

const TRANSPORT_RETRIES = 3;
const DEFAULT_TIMEOUT = 30000; // 30 seconds

export interface HttpClientConfig {
  endpoint: string;
  credentials?: RemoteCredentials;
  adminToken?: string;
  timeout?: number;
}

export class AsyncHttpClient {
  private readonly baseUrl: string;
  private readonly credentials?: RemoteCredentials;
  private readonly adminToken?: string;
  private readonly timeout: number;

  constructor(config: HttpClientConfig) {
    this.baseUrl = config.endpoint.replace(/\/+$/, '');
    this.credentials = config.credentials;
    this.adminToken = config.adminToken;
    this.timeout = config.timeout ?? DEFAULT_TIMEOUT;
  }

  /**
   * Make a signed HTTP request to the Vexinter API
   */
  async request<T>(
    method: string,
    path: string,
    body?: unknown,
    options: {
      credentials?: RemoteCredentials;
      admin?: boolean;
      params?: Record<string, string>;
    } = {}
  ): Promise<T> {
    const creds = options.credentials ?? this.credentials;
    const isAdmin = options.admin && this.adminToken;

    // Prepare body
    let bodyBytes: Uint8Array;
    if (body !== undefined) {
      bodyBytes = new TextEncoder().encode(canonicalJson(body));
    } else {
      bodyBytes = new Uint8Array(0);
    }

    // Build headers
    const headers: Record<string, string> = {
      'Content-Type': 'application/json'
    };

    // Add auth headers if we have credentials and not admin
    if (creds && !isAdmin) {
      Object.assign(headers, buildAuthHeaders(method, path, bodyBytes, creds));
    }

    // Add admin token if admin request
    if (isAdmin) {
      headers['X-Vex-Admin'] = this.adminToken!;
    }

    // Build URL with params
    const url = new URL(`${this.baseUrl}${path}`);
    if (options.params) {
      for (const [key, value] of Object.entries(options.params)) {
        url.searchParams.set(key, value);
      }
    }

    // Retry logic for transport errors
    let lastError: Error | null = null;
    for (let attempt = 0; attempt <= TRANSPORT_RETRIES; attempt++) {
      try {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), this.timeout);

        const response = await fetch(url.toString(), {
          method,
          headers,
          body: bodyBytes.length > 0 ? bodyBytes : undefined,
          signal: controller.signal
        });

        clearTimeout(timeoutId);

        if (response.status >= 400) {
          let detail: unknown;
          try {
            detail = await response.json();
          } catch {
            detail = await response.text();
          }

          // Handle Vexinter-specific errors
          if (response.status === 422 && detail && typeof detail === 'object' && 'reason' in detail) {
            const rejection = detail as { reason: RejectionReason; detail?: string };
            throw new RejectionError(rejection.reason, rejection.detail ?? 'Rejected by server', 422, detail);
          }

          throw new RemoteError(response.status, detail);
        }

        // Handle empty responses
        const contentType = response.headers.get('content-type');
        if (!contentType || !contentType.includes('application/json')) {
          return undefined as T;
        }

        return await response.json() as T;

      } catch (error) {
        lastError = error as Error;

        // Don't retry on non-transport errors
        if (error instanceof RejectionError || error instanceof RemoteError) {
          throw error;
        }

        // Don't retry on abort (timeout)
        if (error instanceof DOMException && error.name === 'AbortError') {
          throw new RemoteError(504, 'Request timeout');
        }

        // If this was the last attempt, throw
        if (attempt === TRANSPORT_RETRIES) {
          throw new RemoteError(502, `Transport error after ${TRANSPORT_RETRIES + 1} attempts: ${lastError.message}`);
        }

        // Wait before retry (exponential backoff)
        await new Promise(resolve => setTimeout(resolve, Math.min(1000 * 2 ** attempt, 5000)));
      }
    }

    throw lastError!;
  }

  /**
   * Close the client (no-op for fetch-based client, kept for interface compatibility)
   */
  async close(): Promise<void> {
    // fetch doesn't need explicit cleanup
  }
}

/**
 * Invoke a tool remotely with idempotency
 */
export async function invokeTool(
  http: AsyncHttpClient,
  taskId: string,
  tool: string,
  args: Record<string, unknown>,
  credentials?: RemoteCredentials
): Promise<RemoteToolResult> {
  const idempotencyKey = generateIdempotencyKey();
  const body = {
    tool,
    args,
    idempotency_key: idempotencyKey
  };

  return http.request<RemoteToolResult>('POST', `/v1/tasks/${taskId}/invoke`, body, { credentials });
}

/**
 * System namespace for dynamic tool access (e.g., t.tools.crm.create_customer)
 */
export class SystemNamespace {
  constructor(
    private readonly http: AsyncHttpClient,
    private readonly taskId: string,
    private readonly system: string,
    private readonly credentials?: RemoteCredentials
  ) {}

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  __getattr__(tool: string): (...args: any[]) => Promise<RemoteToolResult> {
    return async (arg?: Record<string, unknown>) => {
      const args = arg ?? {};
      return invokeTool(this.http, this.taskId, `${this.system}.${tool}`, args, this.credentials);
    };
  }
}

/**
 * Tool namespace for dynamic system access (e.g., t.tools.crm)
 */
export class ToolNamespace {
  constructor(
    private readonly http: AsyncHttpClient,
    private readonly taskId: string,
    private readonly credentials?: RemoteCredentials
  ) {}

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  __getattr__(system: string): SystemNamespace {
    return new SystemNamespace(this.http, this.taskId, system, this.credentials);
  }
}
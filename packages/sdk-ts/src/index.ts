/**
 * Vexinter TypeScript SDK - Main Entry Point
 *
 * @packageDocumentation
 * Provides verified, recoverable, and secure infrastructure for AI agents.
 */

// Types
export * from './types';

// Crypto utilities
export * from './crypto';

// Identity and messaging
export * from './identity';

// Runtime (async)
export { AsyncHttpClient, invokeTool, ToolNamespace, SystemNamespace } from './runtime/client';
export { AsyncRemoteTask } from './runtime/task';
export { AsyncRemoteRuntime } from './runtime/runtime';

// Version
export const VERSION = '0.5.0';

/**
 * Quick start example:
 *
 * ```typescript
 * import { AsyncRemoteRuntime, createAgentKeyMaterial } from '@vexinter/sdk';
 *
 * async function main() {
 *   const keys = createAgentKeyMaterial();
 *   const runtime = new AsyncRemoteRuntime({
 *     endpoint: 'http://localhost:8000',
 *     credentials: { agent_id: 'my-agent', instance_id: 'inst-1', credential_id: 'cred-1', keys }
 *   });
 *
 *   const task = await runtime.task({
 *     agent: 'my-agent',
 *     objective: 'Process order',
 *     condition: { op: 'equals', a: { from: 'billing', path: 'status' }, b: 'paid' }
 *   }).enter();
 *
 *   const result = await task.tools.billing.charge({ amount: 100 });
 *   const verdict = await task.verify();
 *   console.log(verdict.status); // 'cumple' | 'no_cumple' | 'no_concluyente'
 *
 *   await task.exit();
 * }
 * ```
 */
// Auto-generated from OpenAPI spec - DO NOT EDIT MANUALLY
// Run: npm run generate:types

import type { RecoveryCase, VerdictResult, MetricsSnapshot, ChainVerifyResult, CaseDetail, CasePreview, AdminSummary, Plan, TaskCreatedResponse, TaskSummary, TaskDetail, ToolResult, MessageSent, Envelope, Credential, MemoryEpisode, Agent, Instance, EraseResult } from '../index';

export interface AckBody {
  message_id: string;
  body_hash: string;
}

export interface AgentMessageBody {
  to_agent: string;
  content: Record<string, unknown>;
  message_type?: string;
}

export interface AuthLoginBody {
  token: string;
  args?: Record<string, unknown>;
}

export interface BoundBody {
  staleness_bound_s?: number | unknown;
}

export interface CollaboratorBody {
  agent: string;
}

export interface CompleteBody {
  exception?: boolean;
  last_status?: string | unknown;
}

export interface ConditionTemplateBody {
  template_id: string;
  condition: Record<string, unknown>;
  description?: string;
  input_schema?: Record<string, unknown> | unknown;
  status?: "draft" | "approved";
  strict?: boolean | unknown;
}

export interface ConditionTemplateStatusBody {
  status: "draft" | "approved";
}

export interface CredIssueBody {
  instance_id: string;
  signing_pub: string;
  encryption_pub: string;
}

export interface DecideBody {
  action: string;
  operator?: string;
}

export interface EnrollBody {
  agent_id: string;
  display_name?: string;
  allowed_tools?: string[] | unknown;
  allowed_recipients?: string[] | unknown;
  condition_templates_only?: boolean;
  allowed_condition_templates?: string[] | unknown;
  require_approved_templates?: boolean;
  can_delegate?: boolean;
  delegate_allowlist?: string[] | unknown;
}

export interface EnvelopeBody {
  envelope: Record<string, unknown>;
}

export interface EventBody {
  type: string;
  payload?: Record<string, unknown> | unknown;
  task_id?: string | unknown;
  execution_id?: string | unknown;
  agent_id?: string | unknown;
  operation_id?: string | unknown;
  caused_by?: string | unknown;
  depends_on?: string[];
}

export interface GdprErasureBody {
  person_id: string;
  requested_by: string;
  reason: string;
}

export interface GdprVerifyBody {
  verification_token: string;
}

export interface HITLDecideBody {
  case_id: string;
  action: string;
  operator?: string | unknown;
}

export interface InstanceBody {
  agent_id: string;
}

export interface InvokeBody {
  tool: string;
  args?: Record<string, unknown>;
  agent?: string | unknown;
  depends_on?: string[];
  idempotency_key?: string | unknown;
}

export interface MCPInvokeBody {
  system: string;
  tool: string;
  args?: Record<string, unknown>;
}

export interface MemorySearchBody {
  query: string;
  top_k?: number;
  min_score?: number;
}

export interface NotifyAgentsBody {
  to_agents: string[];
  content: Record<string, unknown>;
  message_type?: string;
}

export interface ParallelDelegationBody {
  steps: Record<string, unknown>[];
}

export interface PlanBody {
  plan: Record<string, unknown>;
}

export interface PolicyRuleBody {
  id: string;
  name: string;
  description: string;
  effect: string;
  conditions?: Record<string, unknown>;
  priority?: number;
}

export interface RecoverBody {
  failed_tool?: string | unknown;
  invoked_event?: string | unknown;
}

export interface RedTeamRunBody {
  scenario: string;
  system: string;
  tool: string;
  args?: Record<string, unknown>;
}

export interface RedTeamSuiteBody {
  system: string;
  tool: string;
  args?: Record<string, unknown>;
  critical_only?: boolean;
}

export interface RevokeBody {
  reason?: string;
}

export interface RotateBody {
  signing_pub: string;
  encryption_pub: string;
}

export interface SequentialDelegationBody {
  steps: Record<string, unknown>[];
}

export interface SubTaskDelegateBody {
  agent_id: string;
  objective: string;
  condition?: Record<string, unknown> | unknown;
  condition_template?: string | unknown;
  input?: Record<string, unknown> | unknown;
}

export interface TaskBody {
  agent?: string | unknown;
  objective: string;
  condition?: Record<string, unknown> | unknown;
  condition_template?: string | unknown;
  input?: Record<string, unknown>;
  snapshot?: Record<string, unknown>[];
  untouched?: Record<string, unknown>[];
  idempotency_key?: string | unknown;
  subtask_id?: string | unknown;
  max_tokens?: number | unknown;
  max_usd?: number | unknown;
  model_pricing?: Record<string, Record<string, number>>;
  max_steps?: number | unknown;
  deadline_s?: number | unknown;
  loop_threshold?: number | unknown;
  cycle_threshold?: number | unknown;
  no_progress_window?: number | unknown;
}

export interface TenantAgentBody {
  agent_id: string;
}

export interface TenantBody {
  name: string;
  tier?: string;
  owner_user_id?: string | unknown;
}

export interface TenantConditionPolicyBody {
  condition_templates_only?: boolean | unknown;
  require_approved_templates?: boolean | unknown;
  allowed_condition_templates?: string[] | unknown;
}

export interface TenantMemberBody {
  user_id: string;
  roles?: string[];
}

// API Request/Response types

export type HealthHealthGetResponse = unknown;

export type ReadyReadyGetResponse = unknown;

export type LiveLiveGetResponse = unknown;

export type FullHealthHealthFullGetResponse = unknown;

export type SpaLoginV1AuthLoginPostRequest = AuthLoginBody;

export type SpaSessionV1AuthSessionGetResponse = unknown;

export type CreateTaskV1TasksPostRequest = TaskBody;

export type CreateTaskV1TasksPostResponse = TaskCreatedResponse;

export type ListTasksV1TasksGetResponse = TaskSummary[];

export type InvokeToolV1TasksTaskIdInvokePostRequest = InvokeBody;

export type InvokeToolV1TasksTaskIdInvokePostResponse = unknown;

export type VerifyTaskV1TasksTaskIdVerifyPostResponse = unknown;

export type RecoverTaskV1TasksTaskIdRecoverPostRequest = RecoverBody;

export type RecoverTaskV1TasksTaskIdRecoverPostResponse = unknown;

export type HitlDecideV1TasksTaskIdHitlDecidePostRequest = HITLDecideBody;

export type HitlDecideV1TasksTaskIdHitlDecidePostResponse = unknown;

export type HitlPendingV1TasksTaskIdHitlPendingGetResponse = unknown;

export type HitlOptionsV1TasksTaskIdHitlOptionsCaseIdGetResponse = unknown;

export type McpInvokeV1TasksTaskIdMcpInvokePostRequest = MCPInvokeBody;

export type McpInvokeV1TasksTaskIdMcpInvokePostResponse = unknown;

export type McpListToolsV1TasksTaskIdMcpToolsGetResponse = unknown;

export type PolicyListRulesV1TasksTaskIdPolicyRulesGetResponse = unknown;

export type PolicyAddRuleV1TasksTaskIdPolicyRulesPostRequest = PolicyRuleBody;

export type PolicyAddRuleV1TasksTaskIdPolicyRulesPostResponse = unknown;

export type PolicyRemoveRuleV1TasksTaskIdPolicyRulesRuleIdDeleteResponse = unknown;

export type PolicyEvaluateV1TasksTaskIdPolicyEvaluatePostRequest = Record<string, unknown>;

export type PolicyEvaluateV1TasksTaskIdPolicyEvaluatePostResponse = unknown;

export type RedteamRunV1TasksTaskIdRedteamRunPostRequest = RedTeamRunBody;

export type RedteamRunV1TasksTaskIdRedteamRunPostResponse = unknown;

export type RedteamSuiteV1TasksTaskIdRedteamSuitePostRequest = RedTeamSuiteBody;

export type RedteamSuiteV1TasksTaskIdRedteamSuitePostResponse = unknown;

export type RedteamReportV1TasksTaskIdRedteamReportGetResponse = unknown;

export type RunPlanV1TasksTaskIdPlanPostRequest = PlanBody;

export type RunPlanV1TasksTaskIdPlanPostResponse = unknown;

export type CompleteTaskV1TasksTaskIdCompletePostRequest = CompleteBody;

export type CompleteTaskV1TasksTaskIdCompletePostResponse = unknown;

export type AddCollaboratorV1TasksTaskIdCollaboratorsPostRequest = CollaboratorBody;

export type AddCollaboratorV1TasksTaskIdCollaboratorsPostResponse = unknown;

export type GetTaskV1TasksTaskIdGetResponse = unknown;

export type TaskEventsV1TasksTaskIdEventsGetResponse = unknown;

export type TaskGraphV1TasksTaskIdGraphGetResponse = unknown;

export type TaskAuditV1TasksTaskIdAuditGetResponse = unknown;

export type AppendEventV1StreamsStreamEventsPostRequest = EventBody;

export type AppendEventV1StreamsStreamEventsPostResponse = unknown;


export type PrivacyEraseV1PrivacyErasePostResponse = EraseResult;

export type GdprIndexBackfillV1GdprIndexPostResponse = unknown;

export type GdprPersonV1GdprPersonsPersonIdGetResponse = unknown;

export type GdprRequestErasureV1GdprErasureRequestsPostRequest = GdprErasureBody;

export type GdprRequestErasureV1GdprErasureRequestsPostResponse = unknown;

export type GdprListRequestsV1GdprErasureRequestsGetResponse = unknown;

export type GdprVerifyErasureV1GdprErasureRequestsRequestIdVerifyPostRequest = GdprVerifyBody;

export type GdprVerifyErasureV1GdprErasureRequestsRequestIdVerifyPostResponse = unknown;

export type CompliancePostureV1CompliancePostureGetResponse = unknown;

export type QueryEventsV1EventsGetResponse = Event[];

export type SendMessageV1MessagesPostRequest = EnvelopeBody;

export type SendMessageV1MessagesPostResponse = MessageSent;

export type InboxV1MessagesInboxGetResponse = Envelope[];

export type AckMessageV1MessagesAckPostRequest = AckBody;

export type AckMessageV1MessagesAckPostResponse = void;

export type MsgSequenceV1MessagesSequenceGetResponse = number;

export type EncKeyV1IdentityKeyGetResponse = string;

export type CredentialPublicV1IdentityCredentialsCidPublicGetResponse = unknown;

export type RotateOwnCredentialV1IdentityCredentialsRotatePostRequest = RotateBody;

export type RotateOwnCredentialV1IdentityCredentialsRotatePostResponse = Credential;

export type MemoryV1MemoryGetResponse = MemoryEpisode[];

export type MemoryLessonsV1MemoryLessonsGetResponse = unknown;

export type MemoryApplyLessonV1MemoryLessonsLessonIdApplyPostRequest = Record<string, unknown>;

export type MemoryApplyLessonV1MemoryLessonsLessonIdApplyPostResponse = unknown;

export type MemorySearchV1MemorySearchPostRequest = MemorySearchBody;

export type MemorySearchV1MemorySearchPostResponse = unknown;

export type MemoryPatternsV1MemoryPatternsGetResponse = unknown;

export type MemoryCleanupV1MemoryCleanupPostResponse = unknown;

export type DelegateSubtaskV1TasksTaskIdSubtasksPostRequest = SubTaskDelegateBody;

export type DelegateSubtaskV1TasksTaskIdSubtasksPostResponse = unknown;

export type ListSubtasksV1TasksTaskIdSubtasksGetResponse = unknown;

export type GetSubtaskV1TasksTaskIdSubtasksSubtaskIdGetResponse = unknown;

export type SendAgentMessageV1TasksTaskIdMessagesPostRequest = AgentMessageBody;

export type SendAgentMessageV1TasksTaskIdMessagesPostResponse = unknown;

export type GetAgentMessagesV1TasksTaskIdMessagesGetResponse = unknown;

export type MarkMessageReadV1TasksTaskIdMessagesMessageIdReadPostResponse = unknown;

export type RunSequentialDelegationV1TasksTaskIdDelegationSequentialPostRequest = SequentialDelegationBody;

export type RunSequentialDelegationV1TasksTaskIdDelegationSequentialPostResponse = unknown;

export type RunParallelDelegationV1TasksTaskIdDelegationParallelPostRequest = ParallelDelegationBody;

export type RunParallelDelegationV1TasksTaskIdDelegationParallelPostResponse = unknown;

export type AggregateSubtaskResultsV1TasksTaskIdDelegationAggregateGetResponse = unknown;

export type NotifyAgentsV1TasksTaskIdNotifyPostRequest = NotifyAgentsBody;

export type NotifyAgentsV1TasksTaskIdNotifyPostResponse = unknown;

export type EnrollV1IdentityAgentsPostRequest = EnrollBody;

export type EnrollV1IdentityAgentsPostResponse = Agent;

export type ListAgentsV1IdentityAgentsGetResponse = Agent[];

export type ConditionTemplateRegisterV1AdminConditionTemplatesPostRequest = ConditionTemplateBody;

export type ConditionTemplateRegisterV1AdminConditionTemplatesPostResponse = unknown;

export type ConditionTemplateListV1AdminConditionTemplatesGetResponse = unknown;

export type ConditionTemplateSetStatusV1AdminConditionTemplatesTemplateIdStatusPostRequest = ConditionTemplateStatusBody;

export type ConditionTemplateSetStatusV1AdminConditionTemplatesTemplateIdStatusPostResponse = unknown;

export type ConditionTemplateGetV1AdminConditionTemplatesTemplateIdGetResponse = unknown;

export type ConditionTemplateDeleteV1AdminConditionTemplatesTemplateIdDeleteResponse = unknown;

export type BoundsListV1AdminBoundsGetResponse = unknown;

export type BoundsRedeclareV1AdminBoundsSystemPostRequest = BoundBody;

export type BoundsRedeclareV1AdminBoundsSystemPostResponse = unknown;

export type CreateTenantV1AdminTenantsPostRequest = TenantBody;

export type CreateTenantV1AdminTenantsPostResponse = unknown;

export type ListTenantsV1AdminTenantsGetResponse = unknown;

export type GetTenantV1AdminTenantsTenantIdGetResponse = unknown;

export type SuspendTenantV1AdminTenantsTenantIdSuspendPostResponse = unknown;

export type ActivateTenantV1AdminTenantsTenantIdActivatePostResponse = unknown;

export type AddTenantMemberV1AdminTenantsTenantIdMembersPostRequest = TenantMemberBody;

export type AddTenantMemberV1AdminTenantsTenantIdMembersPostResponse = unknown;

export type ListTenantMembersV1AdminTenantsTenantIdMembersGetResponse = unknown;

export type AssignTenantAgentV1AdminTenantsTenantIdAgentsPostRequest = TenantAgentBody;

export type AssignTenantAgentV1AdminTenantsTenantIdAgentsPostResponse = unknown;

export type UnassignTenantAgentV1AdminTenantsTenantIdAgentsAgentIdDeleteResponse = unknown;

export type SetTenantConditionPolicyV1AdminTenantsTenantIdConditionPolicyPutRequest = TenantConditionPolicyBody;

export type SetTenantConditionPolicyV1AdminTenantsTenantIdConditionPolicyPutResponse = unknown;

export type GetTenantConditionPolicyV1AdminTenantsTenantIdConditionPolicyGetResponse = unknown;

export type SpawnV1IdentityInstancesPostRequest = InstanceBody;

export type SpawnV1IdentityInstancesPostResponse = Instance;

export type ListInstancesV1IdentityInstancesGetResponse = Instance[];

export type IssueV1IdentityCredentialsPostRequest = CredIssueBody;

export type IssueV1IdentityCredentialsPostResponse = Credential;

export type ListCredentialsV1IdentityCredentialsGetResponse = Credential[];

export type RevokeCredV1IdentityCredentialsCidDeleteResponse = unknown;

export type RevokeInstV1IdentityInstancesIidRevokePostRequest = RevokeBody;

export type RevokeInstV1IdentityInstancesIidRevokePostResponse = unknown;

export type CasesV1CasesGetResponse = RecoveryCase[];

export type DecideV1CasesCaseIdDecidePostRequest = DecideBody;

export type DecideV1CasesCaseIdDecidePostResponse = unknown;

export type RunDueV1FollowupsRunDuePostResponse = { executed: number };

export type CheckpointV1CheckpointsPostResponse = { ok: boolean; seq: number };

export type MetricsV1MetricsGetResponse = MetricsSnapshot;

export type PrometheusMetricsMetricsGetResponse = string;

export type ChainsV1ChainsVerifyGetResponse = ChainVerifyResult;

export type CaseDetailJsonV1CasesCaseIdGetResponse = unknown;

export type CasePreviewJsonV1CasesCaseIdPreviewPostResponse = unknown;

export type AdminSummaryV1AdminSummaryGetResponse = AdminSummary;

export type BillingUsageV1BillingUsageGetResponse = unknown;

export type AdminTaskV1AdminTasksTaskIdGetResponse = unknown;

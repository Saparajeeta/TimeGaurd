export type Role = "employee" | "manager" | "payroll_admin";
export type PunchType = "IN" | "OUT" | "BREAK_START" | "BREAK_END";
export type Severity = "CRITICAL" | "HIGH" | "MEDIUM" | "LOW";
export type ExceptionStatus =
  | "OPEN"
  | "PROPOSED"
  | "PENDING_SECOND_APPROVAL"
  | "RESOLVED"
  | "ESCALATED"
  | "REJECTED";
export type BadgeType = "AI" | "FALLBACK" | "ESCALATED" | "NEEDS_2ND_APPROVAL";
export type ActionType =
  | "ADD_MISSING_PUNCH"
  | "ADJUST_PUNCH"
  | "INSERT_BREAK"
  | "REQUEST_EMPLOYEE_CLARIFICATION"
  | "FLAG_FOR_MANAGER"
  | "NO_CHANGE";

export interface ActorIdentity {
  label: string;
  actorId: string;
  role: Role;
}

export interface EmployeeRecord {
  employee_id: string;
  full_name: string;
  department: string;
  role_title: string;
  hourly_rate: number;
}

export interface ShiftRecord {
  shift_id: string;
  employee_id: string;
  work_date: string;
  scheduled_start: string;
  scheduled_end: string;
  scheduled_break_minutes: number;
}

export interface PunchRecord {
  punch_id: string;
  employee_id: string;
  work_date: string;
  punch_type: PunchType;
  timestamp: string;
  note: string | null;
  source: string;
  is_superseded: boolean;
}

export interface Proposal {
  exception_id: string;
  action: ActionType;
  parameters: Record<string, unknown>;
  rationale: string;
  cited_rule_ids: string[];
  evidence_punch_ids: string[];
  confidence: number;
  needs_human: boolean;
}

export interface ValidatorCheckItem {
  check_id: string;
  name: string;
  passed: boolean;
  blocking: boolean;
  failure_code: string | null;
  details: string;
}

export interface PayImpactPreview {
  hourly_rate: number;
  regular_hours_before: number;
  ot_hours_before: number;
  regular_hours_after: number;
  ot_hours_after: number;
  regular_hours_delta: number;
  ot_hours_delta: number;
  total_hours_delta: number;
  scheduled_net_hours: number;
  projected_weekly_hours_after: number;
  estimated_gross_pay_delta: number;
  high_impact_threshold_hours: number;
  requires_second_approver: boolean;
  explanation: string;
}

export interface StoredProposalView {
  proposal_id: string;
  proposal: Proposal;
  source: "AI" | "FALLBACK";
  model_name: string;
  attempts: number;
  retry_errors: string[];
  latency_ms: number;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  validator_checks: ValidatorCheckItem[];
  all_blocking_passed: boolean;
  requires_second_approver: boolean;
  warning_banner: string | null;
  pay_impact: PayImpactPreview;
  created_at: string;
}

export interface TriggeredRuleDetail {
  rule_id: string;
  rule_name: string;
  severity: Severity;
  description: string;
  evidence_punch_ids: string[];
  evidence_summary: string;
  details: Record<string, unknown>;
}

export interface ApprovalRecordView {
  approval_id: string;
  exception_id: string;
  actor_id: string;
  actor_role: string;
  decision: "APPROVE" | "EDIT" | "REJECT";
  approval_step: number;
  comment: string;
  created_at: string;
}

export interface ExceptionSummary {
  exception_id: string;
  employee_id: string;
  employee_name: string;
  department: string;
  work_date: string;
  rule_id: string;
  rule_name: string;
  severity: Severity;
  status: ExceptionStatus;
  payroll_cutoff_at: string;
  evidence_summary: string;
  evidence_punch_ids: string[];
  badges: BadgeType[];
  requires_second_approver: boolean;
  first_approved_by: string | null;
  eligible_for_bulk_approve: boolean;
  proposal_action: string | null;
  proposal_confidence: number | null;
  pay_hours_delta: number | null;
  created_at: string;
  updated_at: string;
}

export interface ExceptionDetailResponse {
  exception: ExceptionSummary;
  employee: EmployeeRecord;
  day_shifts: ShiftRecord[];
  day_punches: PunchRecord[];
  co_triggered_rules: TriggeredRuleDetail[];
  week_worked_hours_to_date: number;
  week_remaining_scheduled_hours: number;
  current_proposal: StoredProposalView | null;
  approvals: ApprovalRecordView[];
  trace_id: string;
}

export interface AuditEntryView {
  id: number;
  ts: string;
  trace_id: string;
  actor: string;
  event_type: string;
  payload: Record<string, unknown>;
  prev_hash: string;
  hash: string;
}

export interface AuditVerifyResponse {
  valid: boolean;
  checked_entries: number;
  broken_at_id: number | null;
  expected_hash: string | null;
  actual_hash: string | null;
  message: string;
}

export interface MetricsResponse {
  llm_provider: string;
  configured_model: string;
  total_punches: number;
  exceptions_total: number;
  exceptions_by_status: Record<string, number>;
  exceptions_by_severity: Record<string, number>;
  proposals_total: number;
  proposals_by_source: Record<string, number>;
  validator_failures_by_code: Record<string, number>;
  total_retries: number;
  escaped_policy_violations: number;
  approvals_total: number;
  second_approvals_pending: number;
  latency_ms_p50: number;
  latency_ms_p95: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  audit_chain_length: number;
  audit_chain_valid: boolean;
}

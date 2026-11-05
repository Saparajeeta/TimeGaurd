import type {
  ActorIdentity,
  AuditEntryView,
  AuditVerifyResponse,
  EmployeeRecord,
  ExceptionDetailResponse,
  ExceptionSummary,
  MetricsResponse,
  Proposal,
  PunchType,
} from "./types";

const API_BASE = "/api";

async function requestJson<T>(
  path: string,
  actor: ActorIdentity,
  init?: RequestInit
): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    "X-Actor-Role": actor.role,
    "X-Actor-Id": actor.actorId,
  };
  const resp = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      ...headers,
      ...(init?.headers as Record<string, string> | undefined),
    },
  });
  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const errBody = await resp.json();
      if (errBody?.detail) {
        detail =
          typeof errBody.detail === "string"
            ? errBody.detail
            : JSON.stringify(errBody.detail);
      }
    } catch {
      // keep fallback HTTP status
    }
    throw new Error(detail);
  }
  return (await resp.json()) as T;
}

export const api = {
  listEmployees(actor: ActorIdentity) {
    return requestJson<EmployeeRecord[]>("/employees", actor);
  },

  listExceptions(actor: ActorIdentity) {
    return requestJson<{ items: ExceptionSummary[]; total: number }>(
      "/exceptions",
      actor
    );
  },

  getException(id: string, actor: ActorIdentity) {
    return requestJson<ExceptionDetailResponse>(`/exceptions/${id}`, actor);
  },

  proposeException(
    id: string,
    actor: ActorIdentity,
    options?: { force_regenerate?: boolean; demo_fault_mode?: string }
  ) {
    return requestJson<ExceptionDetailResponse>(
      `/exceptions/${id}/propose`,
      actor,
      {
        method: "POST",
        body: JSON.stringify(options || { force_regenerate: true }),
      }
    );
  },

  submitDecision(
    id: string,
    actor: ActorIdentity,
    payload: {
      decision: "APPROVE" | "EDIT" | "REJECT";
      comment: string;
      edited_proposal?: Proposal;
    }
  ) {
    return requestJson<{
      exception: ExceptionSummary;
      applied_to_timecard: boolean;
      status_message: string;
    }>(`/exceptions/${id}/decision`, actor, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  bulkApprove(exceptionIds: string[], comment: string, actor: ActorIdentity) {
    return requestJson<{
      approved_count: number;
      skipped_count: number;
      results: Array<{
        exception_id: string;
        approved: boolean;
        reason: string;
      }>;
    }>("/exceptions/bulk-decision", actor, {
      method: "POST",
      body: JSON.stringify({ exception_ids: exceptionIds, comment }),
    });
  },

  ingestPunch(
    actor: ActorIdentity,
    payload: {
      employee_id: string;
      punch_type: PunchType;
      timestamp: string;
      note?: string;
    }
  ) {
    return requestJson<{
      detected_exceptions: ExceptionSummary[];
      resolved_exception_ids: string[];
    }>("/punches", actor, {
      method: "POST",
      body: JSON.stringify(payload),
    });
  },

  getAudit(actor: ActorIdentity) {
    return requestJson<{ entries: AuditEntryView[]; total: number }>(
      "/audit?limit=250",
      actor
    );
  },

  verifyAudit(actor: ActorIdentity) {
    return requestJson<AuditVerifyResponse>("/audit/verify", actor);
  },

  getMetrics(actor: ActorIdentity) {
    return requestJson<MetricsResponse>("/metrics", actor);
  },

  demoTamperAudit(actor: ActorIdentity) {
    return requestJson<{ tampered_row_id: number; message: string }>(
      "/demo/tamper-audit",
      actor,
      { method: "POST" }
    );
  },

  demoReset(actor: ActorIdentity) {
    return requestJson<{ status: string }>("/demo/reset", actor, {
      method: "POST",
    });
  },
};

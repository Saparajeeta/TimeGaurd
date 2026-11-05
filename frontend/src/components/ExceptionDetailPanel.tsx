import { useEffect, useState } from "react";
import type {
  ActorIdentity,
  ExceptionDetailResponse,
  Proposal,
} from "../types";
import { TimelineBar } from "./TimelineBar";

interface DetailProps {
  detail: ExceptionDetailResponse;
  actor: ActorIdentity;
  busy: boolean;
  onPropose: (faultMode?: string) => void;
  onDecision: (
    decision: "APPROVE" | "EDIT" | "REJECT",
    comment: string,
    editedProposal?: Proposal
  ) => void;
}

export function ExceptionDetailPanel({
  detail,
  actor,
  busy,
  onPropose,
  onDecision,
}: DetailProps) {
  const { exception, employee, day_shifts, day_punches, current_proposal, approvals } =
    detail;

  const [comment, setComment] = useState("");
  const [editMode, setEditMode] = useState(false);
  const [editedTimestamp, setEditedTimestamp] = useState("");
  const [editedRationale, setEditedRationale] = useState("");

  useEffect(() => {
    setComment("");
    setEditMode(false);
    if (current_proposal) {
      const p = current_proposal.proposal;
      setEditedRationale(p.rationale);
      if (typeof p.parameters.proposed_timestamp === "string") {
        setEditedTimestamp(p.parameters.proposed_timestamp);
      } else if (typeof p.parameters.new_timestamp === "string") {
        setEditedTimestamp(p.parameters.new_timestamp);
      } else {
        setEditedTimestamp(`${exception.work_date}T17:00:00`);
      }
    }
  }, [exception.exception_id, current_proposal]);

  const isResolved = exception.status === "RESOLVED";
  const isWaitingSecond = exception.status === "PENDING_SECOND_APPROVAL";

  const handleSaveEdit = () => {
    if (!current_proposal) return;
    const base = current_proposal.proposal;
    let updatedParams: Record<string, unknown> = { ...base.parameters };
    if (base.action === "ADD_MISSING_PUNCH") {
      updatedParams = {
        ...base.parameters,
        proposed_timestamp: editedTimestamp,
      };
    } else if (base.action === "ADJUST_PUNCH") {
      updatedParams = {
        ...base.parameters,
        new_timestamp: editedTimestamp,
      };
    }
    const edited: Proposal = {
      ...base,
      parameters: updatedParams,
      rationale: editedRationale,
    };
    onDecision("EDIT", comment || "Manager edited proposal parameters", edited);
  };

  return (
    <div className="card">
      <div className="card-header">
        <div>
          <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
            <span className={`badge sev-${exception.severity}`}>
              {exception.severity}
            </span>
            <span className="mono" style={{ fontWeight: 700 }}>
              {exception.rule_id}
            </span>
            <h2 className="card-title">{exception.rule_name}</h2>
            <span className={`status-pill status-${exception.status}`}>
              {exception.status}
            </span>
          </div>
          <div style={{ fontSize: 12.5, color: "#526075", marginTop: 4 }}>
            Employee: <strong>{employee.full_name}</strong> (
            <span className="mono">{employee.employee_id}</span> — name withheld
            from LLM) &bull; Dept: {employee.department} &bull; Rate: $
            {employee.hourly_rate.toFixed(2)}/hr &bull; Shift Date:{" "}
            <strong>{exception.work_date}</strong>
          </div>
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button
            className="btn"
            disabled={busy || isResolved}
            onClick={() => onPropose()}
            title="Run Context Builder -> LLMClient -> V1-V8 Validator Harness"
          >
            {current_proposal ? "Re-run Proposer" : "Generate AI Proposal"}
          </button>
          <button
            className="btn btn-warning"
            disabled={busy || isResolved}
            onClick={() => onPropose("bad_proposal_fallback")}
            title="Demo Step 6:00 — Inject bad LLM proposals to watch V5/V3/V2 reject retries and engage Deterministic Fallback"
          >
            Demo: Force Bad Proposal &rarr; Fallback
          </button>
        </div>
      </div>

      <div className="card-body">
        {current_proposal?.warning_banner && (
          <div className="warning-banner">{current_proposal.warning_banner}</div>
        )}

        {isWaitingSecond && (
          <div className="warning-banner">
            <strong>Two-Person Approval Gate Active:</strong> Step 1 approved by{" "}
            <span className="mono">{exception.first_approved_by}</span>. Switch
            role in the top-right header to a different manager or{" "}
            <span className="mono">payroll_admin (PAY-01)</span> to complete Step
            2.
          </div>
        )}

        {/* Day Schedule vs Punches Timeline */}
        <div
          style={{
            padding: "12px 14px",
            background: "#f8fafc",
            borderRadius: 8,
            border: "1px solid #dfe4ec",
          }}
        >
          <div style={{ fontWeight: 700, marginBottom: 6 }}>
            Day Timeline — Schedule vs. Recorded Punches
          </div>
          <TimelineBar
            shifts={day_shifts}
            punches={day_punches}
            proposal={current_proposal?.proposal || null}
          />

          <table className="data-table" style={{ marginTop: 10 }}>
            <thead>
              <tr>
                <th>Punch ID</th>
                <th>Type</th>
                <th>Timestamp</th>
                <th>Source</th>
                <th>Untrusted Terminal Note</th>
              </tr>
            </thead>
            <tbody>
              {day_punches.map((p) => (
                <tr
                  key={p.punch_id}
                  style={{ opacity: p.is_superseded ? 0.5 : 1 }}
                >
                  <td className="mono">{p.punch_id}</td>
                  <td>
                    <strong>{p.punch_type}</strong>{" "}
                    {p.is_superseded && "(SUPERSEDED)"}
                  </td>
                  <td className="mono">{p.timestamp}</td>
                  <td className="mono">{p.source}</td>
                  <td>
                    {p.note ? (
                      <div className="untrusted-note-box" style={{ marginTop: 0 }}>
                        <div className="untrusted-note-label">
                          &lt;untrusted_employee_note&gt; (treated as data only)
                        </div>
                        {p.note}
                      </div>
                    ) : (
                      <span style={{ color: "#94a3b8" }}>&mdash;</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {/* Triggered Rules */}
        <div style={{ marginTop: 14 }}>
          <div style={{ fontWeight: 700, marginBottom: 6 }}>
            Triggered Policy Rule(s) &amp; Deterministic Evidence
          </div>
          {detail.co_triggered_rules.length === 0 ? (
            <div style={{ color: "#15803d", fontWeight: 600 }}>
              All rules currently satisfied on this timecard ({exception.status}).
            </div>
          ) : (
            detail.co_triggered_rules.map((r) => (
              <div
                key={r.rule_id}
                style={{
                  padding: "9px 12px",
                  border: "1px solid #dfe4ec",
                  borderRadius: 7,
                  marginBottom: 6,
                }}
              >
                <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                  <span className={`badge sev-${r.severity}`}>{r.severity}</span>
                  <strong className="mono">{r.rule_id}</strong>
                  <span>{r.rule_name}</span>
                  <span style={{ marginLeft: "auto", fontSize: 12, color: "#526075" }}>
                    Evidence: {r.evidence_punch_ids.join(", ") || "Schedule"}
                  </span>
                </div>
                <div style={{ fontSize: 12.5, color: "#334155", marginTop: 4 }}>
                  {r.evidence_summary}
                </div>
              </div>
            ))
          )}
        </div>

        {/* Proposal + Pay Impact + Validator Checklist */}
        {current_proposal && (
          <div className="section-grid">
            {/* Left column: AI / Fallback Proposal + Pay Impact Preview */}
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              <div
                style={{
                  border: "1px solid #dfe4ec",
                  borderRadius: 8,
                  padding: 14,
                }}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    alignItems: "center",
                    marginBottom: 8,
                  }}
                >
                  <span style={{ fontWeight: 700 }}>Governed Proposal</span>
                  <div style={{ display: "flex", gap: 6 }}>
                    <span className={`badge badge-${current_proposal.source}`}>
                      {current_proposal.source}
                    </span>
                    <span className="mono" style={{ color: "#526075" }}>
                      attempts: {current_proposal.attempts} &bull;{" "}
                      {current_proposal.latency_ms.toFixed(1)}ms
                    </span>
                  </div>
                </div>

                <div style={{ marginBottom: 8 }}>
                  <span style={{ color: "#526075", fontSize: 12 }}>Action: </span>
                  <strong className="mono" style={{ fontSize: 13.5 }}>
                    {current_proposal.proposal.action}
                  </strong>
                  <span style={{ marginLeft: 12, color: "#526075", fontSize: 12 }}>
                    Confidence:{" "}
                  </span>
                  <strong>
                    {(current_proposal.proposal.confidence * 100).toFixed(0)}%
                  </strong>
                  <span style={{ marginLeft: 12, color: "#526075", fontSize: 12 }}>
                    needs_human:{" "}
                  </span>
                  <strong>
                    {String(current_proposal.proposal.needs_human)}
                  </strong>
                </div>

                <div
                  style={{
                    background: "#f8fafc",
                    padding: "8px 10px",
                    borderRadius: 6,
                    marginBottom: 8,
                  }}
                >
                  <div style={{ fontSize: 11, color: "#526075", fontWeight: 700 }}>
                    TYPED PARAMETERS
                  </div>
                  <pre
                    className="mono"
                    style={{ margin: "4px 0 0", whiteSpace: "pre-wrap" }}
                  >
                    {JSON.stringify(current_proposal.proposal.parameters, null, 2)}
                  </pre>
                </div>

                <div style={{ fontSize: 13.5, marginBottom: 8 }}>
                  <strong>Rationale:</strong>{" "}
                  {current_proposal.proposal.rationale}
                </div>

                <div style={{ fontSize: 12, color: "#526075" }}>
                  Cited Rules:{" "}
                  <span className="mono">
                    {current_proposal.proposal.cited_rule_ids.join(", ")}
                  </span>{" "}
                  &bull; Evidence Punches:{" "}
                  <span className="mono">
                    {current_proposal.proposal.evidence_punch_ids.join(", ") ||
                      "none"}
                  </span>{" "}
                  &bull; Model:{" "}
                  <span className="mono">{current_proposal.model_name}</span>
                </div>

                {current_proposal.retry_errors.length > 0 && (
                  <div
                    style={{
                      marginTop: 10,
                      padding: 9,
                      borderRadius: 6,
                      background: "#fef2f2",
                      border: "1px solid #fecaca",
                      fontSize: 12,
                    }}
                  >
                    <strong style={{ color: "#b91c1c" }}>
                      Rejected LLM Attempts Caught by Validator Harness:
                    </strong>
                    <ul style={{ margin: "5px 0 0", paddingLeft: 18 }}>
                      {current_proposal.retry_errors.map((err, idx) => (
                        <li key={idx} className="mono" style={{ marginBottom: 3 }}>
                          Attempt #{idx + 1}: {err}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>

              {/* Pay Impact Preview */}
              <div
                style={{
                  border: "1px solid #dfe4ec",
                  borderRadius: 8,
                  padding: 14,
                }}
              >
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    marginBottom: 8,
                  }}
                >
                  <span style={{ fontWeight: 700 }}>
                    Continuous Pay-Impact Preview (Deterministic)
                  </span>
                  {current_proposal.pay_impact.requires_second_approver ? (
                    <span className="badge badge-NEEDS_2ND_APPROVAL">
                      2ND APPROVER REQUIRED
                    </span>
                  ) : (
                    <span className="badge check-pass">SINGLE APPROVER</span>
                  )}
                </div>

                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Bucket</th>
                      <th>Before</th>
                      <th>After</th>
                      <th>Delta</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td>Weekly Regular Hours</td>
                      <td className="mono">
                        {current_proposal.pay_impact.regular_hours_before.toFixed(2)}h
                      </td>
                      <td className="mono">
                        {current_proposal.pay_impact.regular_hours_after.toFixed(2)}h
                      </td>
                      <td className="mono">
                        {current_proposal.pay_impact.regular_hours_delta >= 0
                          ? "+"
                          : ""}
                        {current_proposal.pay_impact.regular_hours_delta.toFixed(2)}h
                      </td>
                    </tr>
                    <tr>
                      <td>Weekly Overtime Hours (1.5x)</td>
                      <td className="mono">
                        {current_proposal.pay_impact.ot_hours_before.toFixed(2)}h
                      </td>
                      <td className="mono">
                        {current_proposal.pay_impact.ot_hours_after.toFixed(2)}h
                      </td>
                      <td className="mono">
                        {current_proposal.pay_impact.ot_hours_delta >= 0 ? "+" : ""}
                        {current_proposal.pay_impact.ot_hours_delta.toFixed(2)}h
                      </td>
                    </tr>
                    <tr>
                      <td>
                        <strong>Estimated Gross Pay Delta</strong>
                      </td>
                      <td colSpan={2} style={{ color: "#526075", fontSize: 12 }}>
                        Projected week:{" "}
                        {current_proposal.pay_impact.projected_weekly_hours_after.toFixed(
                          2
                        )}
                        h
                      </td>
                      <td className="mono" style={{ fontWeight: 800 }}>
                        {current_proposal.pay_impact.estimated_gross_pay_delta >=
                        0
                          ? "+$"
                          : "-$"}
                        {Math.abs(
                          current_proposal.pay_impact.estimated_gross_pay_delta
                        ).toFixed(2)}
                      </td>
                    </tr>
                  </tbody>
                </table>
                <div style={{ fontSize: 12, color: "#526075", marginTop: 8 }}>
                  {current_proposal.pay_impact.explanation}
                </div>
              </div>
            </div>

            {/* Right column: Validator Checklist V1-V8 */}
            <div
              style={{
                border: "1px solid #dfe4ec",
                borderRadius: 8,
                padding: 14,
              }}
            >
              <div style={{ fontWeight: 700, marginBottom: 8 }}>
                Deterministic Validator Harness Checklist (V1–V8)
              </div>
              {current_proposal.validator_checks.map((chk) => {
                const dotClass = chk.passed
                  ? "check-pass"
                  : chk.blocking
                    ? "check-fail-blocking"
                    : "check-fail-routing";
                const dotText = chk.passed
                  ? `${chk.check_id} PASS`
                  : chk.blocking
                    ? `${chk.check_id} FAIL`
                    : `${chk.check_id} GATE`;
                return (
                  <div key={chk.check_id} className="check-row">
                    <span className={`check-dot ${dotClass}`}>{dotText}</span>
                    <div>
                      <div style={{ fontWeight: 700, fontSize: 12.5 }}>
                        {chk.name}
                        {chk.failure_code && (
                          <span
                            className="mono"
                            style={{ marginLeft: 8, color: "#b45309" }}
                          >
                            [{chk.failure_code}]
                          </span>
                        )}
                      </div>
                      <div style={{ fontSize: 12, color: "#526075" }}>
                        {chk.details}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          </div>
        )}

        {/* Human Approval Gate */}
        {current_proposal && !isResolved && (
          <div
            style={{
              marginTop: 16,
              padding: 14,
              borderRadius: 8,
              border: "2px solid #cbd5e1",
              background: "#f8fafc",
            }}
          >
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                marginBottom: 10,
              }}
            >
              <div>
                <strong>Human Approval Gate</strong>{" "}
                <span style={{ fontSize: 12, color: "#526075" }}>
                  (No auto-apply path exists; acting as{" "}
                  <span className="mono">
                    {actor.actorId} [{actor.role}]
                  </span>
                  )
                </span>
              </div>
              {(current_proposal.proposal.action === "ADD_MISSING_PUNCH" ||
                current_proposal.proposal.action === "ADJUST_PUNCH") && (
                <button
                  className="btn"
                  onClick={() => setEditMode((v) => !v)}
                  disabled={busy}
                >
                  {editMode ? "Cancel Edit" : "Edit Timestamp / Rationale"}
                </button>
              )}
            </div>

            {editMode && (
              <div
                style={{
                  display: "grid",
                  gridTemplateColumns: "1fr 2fr auto",
                  gap: 10,
                  marginBottom: 10,
                  alignItems: "end",
                }}
              >
                <div>
                  <label style={{ fontSize: 11.5, fontWeight: 700 }}>
                    Proposed ISO Timestamp
                  </label>
                  <input
                    className="input-field mono"
                    value={editedTimestamp}
                    onChange={(e) => setEditedTimestamp(e.target.value)}
                  />
                </div>
                <div>
                  <label style={{ fontSize: 11.5, fontWeight: 700 }}>
                    Manager Rationale (&le;60 words)
                  </label>
                  <input
                    className="input-field"
                    value={editedRationale}
                    onChange={(e) => setEditedRationale(e.target.value)}
                  />
                </div>
                <button
                  className="btn btn-primary"
                  disabled={busy}
                  onClick={handleSaveEdit}
                >
                  Re-Validate &amp; Apply Edit
                </button>
              </div>
            )}

            <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
              <input
                className="input-field"
                placeholder="Optional audit approval comment (e.g. Verified departure with shift supervisor)..."
                value={comment}
                onChange={(e) => setComment(e.target.value)}
              />
              <button
                className="btn btn-success"
                style={{ whiteSpace: "nowrap" }}
                disabled={busy}
                onClick={() =>
                  onDecision(
                    "APPROVE",
                    comment || "Verified and approved at payroll review"
                  )
                }
              >
                {isWaitingSecond
                  ? "Approve (Step 2 of 2)"
                  : current_proposal.requires_second_approver
                    ? "Approve (Step 1 of 2)"
                    : "Approve & Apply"}
              </button>
              <button
                className="btn btn-danger"
                disabled={busy}
                onClick={() =>
                  onDecision("REJECT", comment || "Rejected by reviewer")
                }
              >
                Reject
              </button>
            </div>
          </div>
        )}

        {/* Approval History */}
        {approvals.length > 0 && (
          <div style={{ marginTop: 14 }}>
            <div style={{ fontWeight: 700, marginBottom: 6 }}>
              Recorded Human Decisions
            </div>
            {approvals.map((a) => (
              <div
                key={a.approval_id}
                style={{
                  fontSize: 12.5,
                  padding: "6px 10px",
                  borderLeft: "3px solid #2563eb",
                  background: "#f8fafc",
                  marginBottom: 5,
                }}
              >
                <strong>Step {a.approval_step}:</strong> {a.decision} by{" "}
                <span className="mono">
                  {a.actor_id} ({a.actor_role})
                </span>{" "}
                at <span className="mono">{a.created_at}</span> &mdash;{" "}
                {a.comment || "No comment"}
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}

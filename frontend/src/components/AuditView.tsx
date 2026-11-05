import type { AuditEntryView, AuditVerifyResponse } from "../types";

interface AuditViewProps {
  entries: AuditEntryView[];
  verifyResult: AuditVerifyResponse | null;
  busy: boolean;
  onVerify: () => void;
  onTamperDemo: () => void;
  onResetDemo: () => void;
}

export function AuditView({
  entries,
  verifyResult,
  busy,
  onVerify,
  onTamperDemo,
  onResetDemo,
}: AuditViewProps) {
  return (
    <div className="card">
      <div className="card-header">
        <div>
          <h2 className="card-title">
            Append-Only SHA-256 Hash-Chained Audit Ledger
          </h2>
          <div style={{ fontSize: 12.5, color: "#526075", marginTop: 3 }}>
            Every punch ingestion, exception detection, validator rejection,
            proposal, and human decision is cryptographically chained:{" "}
            <span className="mono">
              hash = sha256(prev_hash | ts | trace_id | actor | event_type |
              canonical_payload)
            </span>
          </div>
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button
            className="btn btn-primary"
            disabled={busy}
            onClick={onVerify}
          >
            Verify Hash Chain
          </button>
          <button
            className="btn btn-danger"
            disabled={busy}
            onClick={onTamperDemo}
            title="Mutate one SQLite row's payload_json to demonstrate tamper detection"
          >
            Demo: Tamper One DB Row
          </button>
          <button className="btn" disabled={busy} onClick={onResetDemo}>
            Reset Clean Demo Store
          </button>
        </div>
      </div>

      <div className="card-body">
        {verifyResult && (
          <div
            style={{
              padding: "12px 15px",
              borderRadius: 8,
              marginBottom: 14,
              background: verifyResult.valid ? "#dcfce7" : "#fee2e2",
              border: `1px solid ${verifyResult.valid ? "#86efac" : "#fca5a5"}`,
              color: verifyResult.valid ? "#166534" : "#991b1b",
              fontWeight: 700,
            }}
          >
            <div>
              {verifyResult.valid
                ? `VERIFIED INTACT: ${verifyResult.message}`
                : `TAMPER DETECTED: ${verifyResult.message}`}
            </div>
            {!verifyResult.valid && (
              <div className="mono" style={{ marginTop: 6, fontWeight: 500 }}>
                broken_at_id=#{verifyResult.broken_at_id} | expected=
                {verifyResult.expected_hash?.slice(0, 24)}... | actual=
                {verifyResult.actual_hash?.slice(0, 24)}...
              </div>
            )}
          </div>
        )}

        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>#ID</th>
                <th>Timestamp (UTC)</th>
                <th>Actor</th>
                <th>Event Type</th>
                <th>Trace ID</th>
                <th>Prev Hash &rarr; Entry Hash</th>
                <th>Canonical Payload (Notes Hashed)</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => {
                const isBroken = verifyResult?.broken_at_id === e.id;
                return (
                  <tr
                    key={e.id}
                    style={{
                      background: isBroken ? "#fef2f2" : undefined,
                    }}
                  >
                    <td className="mono">#{e.id}</td>
                    <td className="mono">{e.ts}</td>
                    <td className="mono">{e.actor}</td>
                    <td>
                      <span className="status-pill">{e.event_type}</span>
                    </td>
                    <td className="mono">{e.trace_id}</td>
                    <td className="mono">
                      {e.prev_hash.slice(0, 10)}&hellip; &rarr;{" "}
                      <strong>{e.hash.slice(0, 12)}&hellip;</strong>
                    </td>
                    <td className="mono" style={{ maxWidth: 440, wordBreak: "break-all" }}>
                      {JSON.stringify(e.payload)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

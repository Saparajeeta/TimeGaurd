import type { MetricsResponse } from "../types";

interface MetricsViewProps {
  metrics: MetricsResponse | null;
  onRefresh: () => void;
}

export function MetricsView({ metrics, onRefresh }: MetricsViewProps) {
  if (!metrics) {
    return <div className="card card-body">Loading metrics...</div>;
  }

  const failureEntries = Object.entries(metrics.validator_failures_by_code);

  return (
    <div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          marginBottom: 14,
        }}
      >
        <div>
          <h2 style={{ margin: 0, fontSize: 18 }}>
            Observability &amp; Validator Telemetry
          </h2>
          <div style={{ fontSize: 12.5, color: "#526075" }}>
            Provider: <span className="mono">{metrics.llm_provider}</span> &bull;
            Model: <span className="mono">{metrics.configured_model}</span>
          </div>
        </div>
        <button className="btn" onClick={onRefresh}>
          Refresh Metrics
        </button>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">Escaped Policy Violations</div>
          <div
            className="kpi-value"
            style={{
              color:
                metrics.escaped_policy_violations === 0 ? "#15803d" : "#b91c1c",
            }}
          >
            {metrics.escaped_policy_violations}
          </div>
          <div style={{ fontSize: 11.5, color: "#526075" }}>
            Guaranteed 0 by V1–V6 + Simulate-Then-Verify
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">Exceptions (Total / Pending 2nd)</div>
          <div className="kpi-value">
            {metrics.exceptions_total}{" "}
            <span style={{ fontSize: 15, color: "#b45309" }}>
              ({metrics.second_approvals_pending} awaiting 2nd)
            </span>
          </div>
          <div style={{ fontSize: 11.5, color: "#526075" }}>
            Across {metrics.total_punches} recorded punches
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">Proposals (AI vs Fallback)</div>
          <div className="kpi-value">
            {metrics.proposals_by_source["AI"] || 0} AI /{" "}
            {metrics.proposals_by_source["FALLBACK"] || 0} FB
          </div>
          <div style={{ fontSize: 11.5, color: "#526075" }}>
            Total validator retries: {metrics.total_retries}
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">Proposer Latency (p50 / p95)</div>
          <div className="kpi-value">
            {metrics.latency_ms_p50.toFixed(1)}ms{" "}
            <span style={{ fontSize: 15, color: "#526075" }}>
              / {metrics.latency_ms_p95.toFixed(1)}ms
            </span>
          </div>
          <div style={{ fontSize: 11.5, color: "#526075" }}>
            Tokens: {metrics.total_prompt_tokens} in /{" "}
            {metrics.total_completion_tokens} out
          </div>
        </div>

        <div className="kpi-card">
          <div className="kpi-label">Audit Hash Chain</div>
          <div
            className="kpi-value"
            style={{
              color: metrics.audit_chain_valid ? "#15803d" : "#b91c1c",
            }}
          >
            {metrics.audit_chain_valid ? "VALID" : "TAMPERED"}
          </div>
          <div style={{ fontSize: 11.5, color: "#526075" }}>
            {metrics.audit_chain_length} append-only ledger rows
          </div>
        </div>
      </div>

      <div className="section-grid">
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">
              Validator Failure &amp; Routing Code Counts
            </h3>
          </div>
          <div className="card-body">
            {failureEntries.length === 0 ? (
              <div style={{ color: "#526075" }}>
                No validator failures recorded yet.
              </div>
            ) : (
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Validator Code</th>
                    <th>Count</th>
                  </tr>
                </thead>
                <tbody>
                  {failureEntries.map(([code, count]) => (
                    <tr key={code}>
                      <td className="mono">{code}</td>
                      <td>
                        <strong>{count}</strong>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Exception Breakdown by Status &amp; Severity</h3>
          </div>
          <div className="card-body">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Dimension</th>
                  <th>Bucket</th>
                  <th>Count</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(metrics.exceptions_by_status).map(([st, c]) => (
                  <tr key={`st-${st}`}>
                    <td>Status</td>
                    <td className="mono">{st}</td>
                    <td>
                      <strong>{c}</strong>
                    </td>
                  </tr>
                ))}
                {Object.entries(metrics.exceptions_by_severity).map(([sv, c]) => (
                  <tr key={`sv-${sv}`}>
                    <td>Severity</td>
                    <td>
                      <span className={`badge sev-${sv}`}>{sv}</span>
                    </td>
                    <td>
                      <strong>{c}</strong>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
  );
}

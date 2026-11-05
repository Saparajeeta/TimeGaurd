import type { Proposal, PunchRecord, ShiftRecord } from "../types";

interface TimelineBarProps {
  shifts: ShiftRecord[];
  punches: PunchRecord[];
  proposal: Proposal | null;
}

function toEpochMinutes(iso: string): number {
  const ms = Date.parse(iso);
  return Number.isNaN(ms) ? 0 : ms / 60000;
}

function shortHm(iso: string): string {
  const parts = iso.split("T");
  if (parts.length < 2) return iso;
  return parts[1].slice(0, 5);
}

export function TimelineBar({ shifts, punches, proposal }: TimelineBarProps) {
  const allTimes: number[] = [];
  for (const s of shifts) {
    allTimes.push(toEpochMinutes(s.scheduled_start));
    allTimes.push(toEpochMinutes(s.scheduled_end));
  }
  for (const p of punches) {
    allTimes.push(toEpochMinutes(p.timestamp));
  }

  const proposedMarkers: Array<{ label: string; ts: string }> = [];
  if (proposal) {
    if (
      proposal.action === "ADD_MISSING_PUNCH" &&
      typeof proposal.parameters.proposed_timestamp === "string"
    ) {
      proposedMarkers.push({
        label: `+${String(proposal.parameters.punch_type)} ${shortHm(proposal.parameters.proposed_timestamp)}`,
        ts: proposal.parameters.proposed_timestamp,
      });
      allTimes.push(toEpochMinutes(proposal.parameters.proposed_timestamp));
    } else if (
      proposal.action === "INSERT_BREAK" &&
      typeof proposal.parameters.break_start === "string" &&
      typeof proposal.parameters.break_end === "string"
    ) {
      proposedMarkers.push({
        label: `+BRK ${shortHm(proposal.parameters.break_start)}-${shortHm(proposal.parameters.break_end)}`,
        ts: proposal.parameters.break_start,
      });
      allTimes.push(toEpochMinutes(proposal.parameters.break_start));
      allTimes.push(toEpochMinutes(proposal.parameters.break_end));
    } else if (
      proposal.action === "ADJUST_PUNCH" &&
      typeof proposal.parameters.new_timestamp === "string"
    ) {
      proposedMarkers.push({
        label: `ADJ ${shortHm(proposal.parameters.new_timestamp)}`,
        ts: proposal.parameters.new_timestamp,
      });
      allTimes.push(toEpochMinutes(proposal.parameters.new_timestamp));
    }
  }

  if (allTimes.length === 0) {
    return <div className="mono">No schedule or punch timestamps on this day.</div>;
  }

  const minMin = Math.min(...allTimes) - 45;
  const maxMin = Math.max(...allTimes) + 45;
  const span = Math.max(60, maxMin - minMin);
  const pct = (iso: string) =>
    Math.min(96, Math.max(4, ((toEpochMinutes(iso) - minMin) / span) * 100));

  return (
    <div>
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          fontSize: 12,
          color: "#526075",
        }}
      >
        <span>
          <strong>Blue bar:</strong> Scheduled Shift{" "}
          {shifts.length > 0
            ? shifts
                .map(
                  (s) =>
                    `${shortHm(s.scheduled_start)}–${shortHm(s.scheduled_end)} (${s.scheduled_break_minutes}m brk)`
                )
                .join(", ")
            : "(Unscheduled)"}
        </span>
        <span>
          <strong>Dark pins:</strong> Actual Punches &nbsp;|&nbsp;{" "}
          <strong style={{ color: "#15803d" }}>Green pin:</strong> Proposed Fix
        </span>
      </div>

      <div className="timeline-track">
        {shifts.map((s) => {
          const left = pct(s.scheduled_start);
          const right = pct(s.scheduled_end);
          return (
            <div
              key={s.shift_id}
              className="timeline-shift-bar"
              style={{
                left: `${left}%`,
                width: `${Math.max(3, right - left)}%`,
              }}
              title={`Shift ${s.shift_id}: ${s.scheduled_start} -> ${s.scheduled_end}`}
            />
          );
        })}

        {punches.map((p) => (
          <div
            key={p.punch_id}
            className={`timeline-punch-pin ${p.is_superseded ? "superseded" : ""}`}
            style={{ left: `${pct(p.timestamp)}%` }}
            title={`${p.punch_id}: ${p.punch_type} at ${p.timestamp} (${p.source})`}
          >
            {p.punch_type === "BREAK_START"
              ? "BRK-S"
              : p.punch_type === "BREAK_END"
                ? "BRK-E"
                : p.punch_type}{" "}
            {shortHm(p.timestamp)}
          </div>
        ))}

        {proposedMarkers.map((m, idx) => (
          <div
            key={idx}
            className="timeline-punch-pin proposed"
            style={{ left: `${pct(m.ts)}%` }}
          >
            {m.label}
          </div>
        ))}
      </div>
    </div>
  );
}

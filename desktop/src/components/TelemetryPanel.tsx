import type { TurnPhase } from "../lib/eventReducer";
import type { ConnectionStatus } from "../lib/eventStream";
import { modeLabel } from "../lib/format";
import type { ConversationSummary, Health, Mode } from "../lib/types";
import { LockIcon } from "./Icons";

interface TelemetryPanelProps {
  health: Health | null;
  conversation: ConversationSummary | null;
  phase: TurnPhase;
  effectiveMode: Mode | null;
  override: Mode | null;
  connection: ConnectionStatus;
  objective: string | null;
}

const CONNECTION_LABEL: Record<ConnectionStatus, string> = {
  connecting: "Linking…",
  online: "Connected",
  reconnecting: "Reconnecting…",
  unauthorized: "Authentication failed",
};

const TURN_LABEL: Record<TurnPhase, string> = {
  idle: "Idle",
  thinking: "Routing",
  responding: "Responding",
};

function modelStatus(health: Health | null): { label: string; tone: "ok" | "warn" | "bad" } {
  if (!health) return { label: "Checking…", tone: "warn" };
  if (!health.model.runtime_reachable) return { label: "Ollama offline", tone: "bad" };
  if (!health.model.available) return { label: "Model not installed", tone: "warn" };
  return { label: "Ready", tone: "ok" };
}

function Row({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: string;
  tone?: "neutral" | "ok" | "warn" | "bad";
}) {
  return (
    <div className="telemetry-row">
      <dt>{label}</dt>
      <dd className={`telemetry-value telemetry-value--${tone}`}>{value}</dd>
    </div>
  );
}

function Capability({ name, locked }: { name: string; locked: boolean }) {
  return (
    <li className={`capability${locked ? " capability--locked" : ""}`}>
      <span className={`capability__dot${locked ? "" : " capability__dot--on"}`} aria-hidden="true" />
      <span className="capability__name">{name}</span>
      <span className="capability__state">
        {locked ? (
          <>
            <LockIcon /> Phase 2+
          </>
        ) : (
          "Online"
        )}
      </span>
    </li>
  );
}

export function TelemetryPanel({
  health,
  conversation,
  phase,
  effectiveMode,
  override,
  connection,
  objective,
}: TelemetryPanelProps) {
  const model = modelStatus(health);
  const modeValue = effectiveMode ?
      `${modeLabel(effectiveMode)}${override ? " · manual" : " · auto"}`
    : "Awaiting first turn";

  return (
    <aside className="telemetry" aria-label="Mission telemetry">
      <section className="panel">
        <h2 className="panel__title">Mission telemetry</h2>
        <dl className="telemetry-grid">
          <Row label="Core" value="Online" tone="ok" />
          <Row
            label="Event link"
            value={CONNECTION_LABEL[connection]}
            tone={connection === "online" ? "ok" : connection === "unauthorized" ? "bad" : "warn"}
          />
          <Row label="Model" value={model.label} tone={model.tone} />
          <Row label="Model id" value={health?.model.configured_model ?? "—"} />
          <Row label="Runtime" value={health?.model.runtime_version ?? "—"} />
          <Row label="Turn" value={TURN_LABEL[phase]} tone={phase === "idle" ? "neutral" : "ok"} />
          <Row label="Mode" value={modeValue} />
          <Row label="Session" value={conversation?.id ?? "—"} />
        </dl>
      </section>

      <section className="panel">
        <h2 className="panel__title">Capabilities</h2>
        <ul className="capabilities">
          <Capability name="Conversation" locked={false} />
          <Capability name="Local routing" locked={false} />
          <Capability name="Task execution" locked />
          <Capability name="Voice interface" locked />
          <Capability name="Windows control" locked />
          <Capability name="Long-term memory" locked />
        </ul>
      </section>

      <section className="panel panel--objective">
        <h2 className="panel__title">Captured objective</h2>
        {objective ? (
          <>
            <p className="objective-text">“{objective}”</p>
            <p className="objective-note">
              <LockIcon />
              Logged only. Nothing was executed.
            </p>
          </>
        ) : (
          <p className="objective-empty">
            No task captured in this session. If you ask Sora to act on your computer, the request is
            recorded here — not executed.
          </p>
        )}
      </section>
    </aside>
  );
}

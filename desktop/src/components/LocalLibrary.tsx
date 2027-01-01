import { useEffect, useState, type FormEvent } from "react";

import type { SoraApi } from "../lib/api";
import type { LocalTask, MemoryDraft, MemoryItem, SetupStatus, WorkflowVersion } from "../lib/types";
import { CloseIcon } from "./Icons";

type View = "Memory" | "Workflows" | "Tasks" | "Setup";

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "The local request failed.";
}

export function LocalLibrary(
  { api, activeId, onClose }: { api: SoraApi; activeId: string | null; onClose: () => void },
) {
  const [view, setView] = useState<View>("Memory");
  return (
    <section className="voice-settings local-library" aria-label="Local library">
      <header className="voice-settings__head">
        <nav className="local-library__actions" aria-label="Library sections">
          {(["Memory", "Workflows", "Tasks", "Setup"] as const).map((item) => (
            <button type="button" className="mode-chip" aria-pressed={view === item} key={item}
              onClick={() => setView(item)}>{item}</button>
          ))}
        </nav>
        <button type="button" className="icon-btn icon-btn--sm" aria-label="Close local library" onClick={onClose}>
          <CloseIcon />
        </button>
      </header>
      {view === "Memory" && <MemoryView key={activeId} api={api} activeId={activeId} />}
      {view === "Workflows" && <WorkflowView api={api} activeId={activeId} onRun={() => setView("Tasks")} />}
      {view === "Tasks" && <TasksView key={activeId} api={api} activeId={activeId} />}
      {view === "Setup" && <SetupView api={api} />}
    </section>
  );
}

const NEW_MEMORY: MemoryDraft = {
  label: "", value: "", kind: "preference", conversation_id: null, sensitivity: "normal",
};

function MemoryView({ api, activeId }: { api: SoraApi; activeId: string | null }) {
  const [items, setItems] = useState<MemoryItem[] | null>(null);
  const [draft, setDraft] = useState<MemoryDraft>(NEW_MEMORY);
  const [editing, setEditing] = useState<string>();
  const [forgetting, setForgetting] = useState<string>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    void api.listMemory(activeId).then(
      (data) => { if (active) setItems(data); },
      (failure) => { if (active) setError(errorMessage(failure)); },
    );
    return () => { active = false; };
  }, [api, activeId]);
  function reset() {
    setEditing(undefined);
    setDraft(NEW_MEMORY);
  }
  async function change(item?: MemoryItem) {
    setPending(true);
    setError("");
    try {
      if (item) await api.forgetMemory(item.id);
      else await api.saveMemory(draft, editing);
      if (!item || item.id === editing) reset();
      setForgetting(undefined);
      setItems(await api.listMemory(activeId));
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      <p>Save preferences or facts locally. Private entries stay out of reply context.</p>
      <form className="local-library__form" onSubmit={(event) => { event.preventDefault(); void change(); }}>
        <label>Label<input required maxLength={90} value={draft.label}
          onChange={(event) => setDraft({ ...draft, label: event.target.value })} /></label>
        <label>Value<textarea required maxLength={600} rows={2} value={draft.value}
          onChange={(event) => setDraft({ ...draft, value: event.target.value })} /></label>
        <div className="local-library__actions">
          <label>Type <select value={draft.kind} onChange={(event) =>
            setDraft({ ...draft, kind: event.target.value === "fact" ? "fact" : "preference" })}>
            <option value="preference">Preference</option><option value="fact">Fact</option>
          </select></label>
          <label><input type="checkbox" checked={!!draft.conversation_id} disabled={!activeId}
            onChange={(event) => setDraft({ ...draft, conversation_id: event.target.checked ? activeId : null })} />
            This conversation</label>
          <label><input type="checkbox" checked={draft.sensitivity === "private"}
            onChange={(event) => setDraft({ ...draft, sensitivity: event.target.checked ? "private" : "normal" })} />
            Private</label>
        </div>
        <div className="local-library__actions">
          <button className="mode-chip" type="submit" disabled={pending || !draft.label.trim() || !draft.value.trim()}>
            {editing ? "Save changes" : "Remember"}</button>
          {editing && <button className="mode-chip" type="button" onClick={reset}>Cancel edit</button>}
        </div>
      </form>
      {error && <p className="voice-settings__error" role="alert">{error}</p>}
      {!items && !error && <p role="status">Loading memories…</p>}
      {items?.length === 0 && <p>No saved memories.</p>}
      {items?.map((item) => (
        <details key={item.id}>
          <summary>{item.label} · {item.kind}{item.sensitivity === "private" ? " · private" : ""}</summary>
          <p>{item.value}</p>
          <p className="micro">{item.scope ? "This conversation" : "All conversations"} ·
            {item.source_id ? ` Task ${item.source_id}` : " Saved by you"}</p>
          <div className="local-library__actions">
            {item.kind !== "episode" && <button className="mode-chip" type="button" disabled={pending} onClick={() => {
              setEditing(item.id);
              setDraft({
                label: item.label, value: item.value, kind: item.kind === "fact" ? "fact" : "preference",
                conversation_id: item.scope || null, sensitivity: item.sensitivity,
              });
            }}>Edit</button>}
            <button className="mode-chip" type="button" disabled={pending}
              onClick={() => forgetting === item.id ? void change(item) : setForgetting(item.id)}>
              {forgetting === item.id ? "Confirm forget" : "Forget"}
            </button>
            {forgetting === item.id && <button className="mode-chip" type="button"
              onClick={() => setForgetting(undefined)}>Keep</button>}
          </div>
        </details>
      ))}
    </>
  );
}

function WorkflowView({ api, activeId, onRun }: { api: SoraApi; activeId: string | null; onRun: () => void }) {
  const [versions, setVersions] = useState<WorkflowVersion[] | null>(null);
  const [slug, setSlug] = useState("");
  const [path, setPath] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    void api.listWorkflows().then(
      (data) => { if (active) setVersions(data); },
      (failure) => { if (active) setError(errorMessage(failure)); },
    );
    return () => { active = false; };
  }, [api]);
  async function apply(action: () => Promise<unknown>, run = false) {
    setPending(true);
    setError("");
    try {
      await action();
      if (run) onRun();
      else setVersions(await api.listWorkflows());
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setPending(false);
    }
  }
  function propose(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void apply(() => api.proposeWorkflow(slug, path));
  }
  return (
    <>
      <p>Propose a read-only workflow from workspace documentation, then review its exact steps before enabling it.</p>
      <form className="local-library__form" onSubmit={propose}>
        <label>Workflow name<input required pattern="[a-z][a-z0-9_]{1,39}" maxLength={40}
          placeholder="project_check" value={slug} onChange={(event) => setSlug(event.target.value)} /></label>
        <label>Workspace document<input required maxLength={260} placeholder="docs/project-check.md"
          value={path} onChange={(event) => setPath(event.target.value)} /></label>
        <button className="mode-chip" type="submit" disabled={pending}>{pending ? "Working…" : "Propose workflow"}</button>
      </form>
      {error && <p className="voice-settings__error" role="alert">{error}</p>}
      {!versions && !error && <p role="status">Loading workflows…</p>}
      {versions?.length === 0 && <p>No workflow versions yet.</p>}
      {versions?.map((item) => (
        <details key={`${item.slug}:${item.version}`}>
          <summary>{item.slug} v{item.version} · {item.status}</summary>
          <p>{item.draft.name} · Source: {item.source_path}</p>
          <pre>{JSON.stringify(item.draft.plan.steps, null, 2)}</pre>
          <div className="local-library__actions">
            <button className="mode-chip" type="button" disabled={pending}
              onClick={() => void apply(() => api.reviewWorkflow(item, item.status === "enabled" ? "disable" : "enable"))}>
              {item.status === "enabled" ? "Disable" : "Approve and enable this version"}
            </button>
            {item.status === "enabled" && activeId && <button className="mode-chip" type="button" disabled={pending}
              onClick={() => void apply(() => api.runWorkflow(item, activeId), true)}>Run reviewed workflow</button>}
          </div>
        </details>
      ))}
    </>
  );
}

function TasksView({ api, activeId }: { api: SoraApi; activeId: string | null }) {
  const [tasks, setTasks] = useState<LocalTask[] | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!activeId) return;
    let active = true;
    async function refresh(id: string) {
      try {
        const data = await api.listTasks(id);
        if (active) setTasks(data);
      } catch (failure) {
        if (active) setError(errorMessage(failure));
      }
    }
    void refresh(activeId);
    const timer = window.setInterval(() => void refresh(activeId), 3000);
    return () => { active = false; window.clearInterval(timer); };
  }, [api, activeId]);
  async function act(id: string, action: "pause" | "resume" | "cancel") {
    setPending(true);
    setError("");
    try {
      const updated = await api.controlTask(id, action);
      setTasks((items) => items?.map((task) => task.id === id ? updated : task) ?? null);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setPending(false);
    }
  }
  return (
    <>
      {error && <p role="alert" className="voice-settings__error">{error}</p>}
      {!activeId && <p>Open a conversation to see its tasks.</p>}
      {activeId && !tasks && !error && <p role="status">Loading tasks…</p>}
      {tasks?.length === 0 && <p>No tasks in this conversation.</p>}
      {tasks?.map((task) => (
        <details key={task.id}>
          <summary>{task.objective} · {task.status.replaceAll("_", " ")}</summary>
          {task.error_message && <p>{task.error_message}</p>}
          <div className="local-library__actions">
            {["queued", "running", "planning", "replanning"].includes(task.status) &&
              <button className="mode-chip" disabled={pending} type="button"
                onClick={() => void act(task.id, "pause")}>Pause</button>}
            {["paused", "recovering"].includes(task.status) &&
              <button className="mode-chip" disabled={pending} type="button"
                onClick={() => void act(task.id, "resume")}>Resume</button>}
            {!["completed", "failed", "blocked", "cancelled"].includes(task.status) &&
              <button className="mode-chip" disabled={pending} type="button"
                onClick={() => void act(task.id, "cancel")}>Cancel task</button>}
          </div>
        </details>
      ))}
    </>
  );
}

function SetupView({ api }: { api: SoraApi }) {
  const [status, setStatus] = useState<SetupStatus>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    let active = true;
    void api.setupStatus().then(
      (data) => { if (active) setStatus(data); },
      (failure) => { if (active) setError(errorMessage(failure)); },
    );
    return () => { active = false; };
  }, [api, revision]);
  return (
    <>
      <button className="mode-chip" type="button" onClick={() => {
        setError(""); setStatus(undefined); setRevision((value) => value + 1);
      }}>Check local setup</button>
      {error && <p role="alert" className="voice-settings__error">{error}</p>}
      {!status && !error && <p role="status">Checking local setup…</p>}
      {status && <>
        <p>Ollama: {status.ollama_reachable ? "reachable" : "not reachable"}</p>
        <p>{status.model}: {status.model_installed ? "installed" : "not confirmed"}</p>
        <p>Voice Worker: {status.voice_status.replaceAll("_", " ")}</p>
        <p>Voice profile: {status.voice_profile_active ? "active" : "none"}</p>
        <p>Setup checks do not download models or open the microphone.</p>
      </>}
    </>
  );
}

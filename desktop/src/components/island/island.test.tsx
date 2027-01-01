import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ApprovalPanel } from "./ApprovalPanel";
import { CompletedPill } from "./CompactPill";
import { ErrorPanel } from "./ErrorPanel";
import { ListeningPill } from "./ListeningPill";
import { ReadyPill } from "./ReadyPill";
import { TaskExecutionPanel } from "./TaskPanel";
import { Waveform } from "./Waveform";
import type { TaskDetail } from "../../lib/types";

const task: TaskDetail = {
  objective: "Tidy the Downloads folder",
  skill: "files",
  steps: [
    { title: "List files", status: "done" },
    { title: "Group by type", status: "active" },
    { title: "Move files", status: "pending" },
    { title: "Report summary", status: "skipped" },
  ],
  progress: { completed: 1, total: 4 },
};

describe("CompactPill surfaces", () => {
  it("ready pill is a compact, explicit entry point to the conversation", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<ReadyPill onOpen={onOpen} />);
    const pill = screen.getByRole("button", { name: "Open SORA conversation" });
    expect(pill).toHaveClass("ready-pill");
    expect(pill).toHaveTextContent("SORA");
    expect(within(pill).getByTestId("sora-mark")).toHaveAttribute("data-state", "activated");
    await user.click(pill);
    expect(onOpen).toHaveBeenCalledOnce();
  });

  it("completed pill shows a success indicator and reopens on activation", async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<CompletedPill onOpen={onOpen} />);

    const pill = screen.getByTestId("completed-pill");
    expect(pill).toHaveTextContent("Done");
    expect(pill).toHaveTextContent("Reply ready");
    expect(within(pill).getByTestId("sora-mark")).toHaveAttribute("data-state", "completed");
    await user.click(pill);
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("listening pill shows the waveform and microphone activity indicator", () => {
    render(<ListeningPill />);
    const pill = screen.getByTestId("listening-pill");
    expect(pill).toHaveTextContent("Listening");
    expect(within(pill).getByTestId("mic-indicator")).toBeInTheDocument();
    const waveform = within(pill).getByTestId("waveform");
    expect(waveform).toHaveAttribute("data-tone", "listening");
    expect(waveform).toHaveAttribute("data-audio", "ambient");
    expect(waveform).toHaveAttribute("aria-label", "Microphone input level");
    // No live audio stream exists in this build: nothing claims measured audio.
    expect(waveform.querySelectorAll(".waveform__bar--live")).toHaveLength(0);
  });
});

describe("Waveform", () => {
  it("uses live bar heights when Web Audio levels are supplied", () => {
    render(<Waveform levels={[0.25, 1, 0.1]} tone="speaking" label="Voice" />);
    const waveform = screen.getByTestId("waveform");
    expect(waveform).toHaveAttribute("data-audio", "live");
    const bars = waveform.querySelectorAll<HTMLElement>(".waveform__bar--live");
    expect(bars).toHaveLength(3);
    // Clamped to a minimum height so a silent bin still shows a resting bar.
    expect(bars[0]?.style.height).toBe("25%");
    expect(bars[1]?.style.height).toBe("100%");
    expect(bars[2]?.style.height).toBe("14%");
  });

  it("renders the requested number of ambient bars without live data", () => {
    render(<Waveform bars={5} label="Listening" />);
    const waveform = screen.getByTestId("waveform");
    expect(waveform).toHaveAttribute("data-audio", "ambient");
    expect(waveform.querySelectorAll(".waveform__bar")).toHaveLength(5);
    expect(waveform.querySelectorAll(".waveform__bar--live")).toHaveLength(0);
  });
});

describe("TaskExecutionPanel", () => {
  it("shows the current task, active skill, steps and real progress", () => {
    render(<TaskExecutionPanel task={task} />);
    const panel = screen.getByTestId("task-panel");
    expect(panel).toHaveAttribute("aria-label", "SORA task execution");
    expect(screen.getByTestId("task-objective")).toHaveTextContent("Tidy the Downloads folder");
    expect(screen.getByTestId("task-skill")).toHaveTextContent("files");
    expect(screen.getByTestId("task-progress-count")).toHaveTextContent("1 of 4 steps · 25%");
    const bar = screen.getByRole("progressbar", { name: "Task progress" });
    expect(bar).toHaveAttribute("aria-valuenow", "1");
    expect(bar).toHaveAttribute("aria-valuemax", "4");

    const steps = within(screen.getByTestId("task-steps")).getAllByRole("listitem");
    expect(steps).toHaveLength(4);
    expect(steps[1]).toHaveAttribute("data-status", "active");
    expect(steps[1]).toHaveAttribute("aria-current", "step");
    expect(steps[1]).toHaveTextContent("Group by type");
    expect(steps[1]).toHaveTextContent("In progress");
    expect(steps[0]).toHaveTextContent("Done");
    expect(steps[3]).toHaveTextContent("Skipped");
    expect(within(screen.getByTestId("task-steps")).getByText("List files")).toBeInTheDocument();
  });

  it("derives progress from step statuses when the core sends no explicit progress", () => {
    render(
      <TaskExecutionPanel
        task={{
          objective: "Two step task",
          skill: null,
          steps: [
            { title: "One", status: "done" },
            { title: "Two", status: "done" },
            { title: "Three", status: "pending" },
          ],
          progress: null,
        }}
      />,
    );
    expect(screen.getByTestId("task-progress-count")).toHaveTextContent("2 of 3 steps · 67%");
    expect(screen.getByTestId("task-skill")).toHaveTextContent("No skill assigned");
  });

  it("says so honestly when the task engine has not reported details", () => {
    render(<TaskExecutionPanel task={null} />);
    expect(screen.getByTestId("task-panel")).toBeInTheDocument();
    expect(screen.getByTestId("task-empty")).toHaveTextContent(
      "The task engine has not reported any task details yet.",
    );
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });

  it("does not invent steps when the task has none yet", () => {
    render(
      <TaskExecutionPanel
        task={{ objective: "Just started", skill: "files", steps: [], progress: null }}
      />,
    );
    expect(screen.getByTestId("task-objective")).toHaveTextContent("Just started");
    expect(screen.getByText("No steps have been planned yet.")).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
  });
});

describe("ApprovalPanel", () => {
  it("shows the requested action and keeps approve/reject disabled without an actionable request", () => {
    render(
      <ApprovalPanel
        approval={{
          id: "apr_1",
          title: "Delete 12 temporary files",
          summary: "SORA wants to remove the files in C:\\Temp\\build-cache.",
          risk: "medium",
        }}
      />,
    );
    const panel = screen.getByTestId("approval-panel");
    expect(screen.getByTestId("agent-state-label")).toHaveTextContent("Approval required");
    expect(screen.getByTestId("approval-title")).toHaveTextContent("Delete 12 temporary files");
    expect(screen.getByTestId("approval-summary")).toHaveTextContent("C:\\Temp\\build-cache");
    expect(screen.getByTestId("approval-risk")).toHaveTextContent("Risk · medium");

    const approve = within(panel).getByRole("button", { name: "Approve" });
    const reject = within(panel).getByRole("button", { name: "Reject" });
    expect(approve).toBeDisabled();
    expect(reject).toBeDisabled();
    expect(screen.getByTestId("approval-note")).toHaveTextContent(
      "Approve and reject are unavailable because this prompt has no actionable approval request.",
    );
  });

  it("wires decisions when actions are enabled by a real security kernel", async () => {
    const user = userEvent.setup();
    const onApprove = vi.fn();
    const onReject = vi.fn();
    render(
      <ApprovalPanel approval={null} actionsEnabled onApprove={onApprove} onReject={onReject} />,
    );
    expect(screen.getByTestId("approval-title")).toHaveTextContent(
      "SORA is requesting permission",
    );
    expect(screen.queryByTestId("approval-note")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Approve" }));
    await user.click(screen.getByRole("button", { name: "Reject" }));
    expect(onApprove).toHaveBeenCalledTimes(1);
    expect(onReject).toHaveBeenCalledTimes(1);
  });

  it("shows the exact capability, arguments, and expiry for an approval", () => {
    render(
      <ApprovalPanel
        approval={{
          id: "apr_2",
          title: "Launch VS Code",
          summary: "SORA requests permission to launch the approved application.",
          risk: "R2",
          capability: "app.launch",
          arguments: { app_id: "vscode", workspace_path: "sora" },
          expiresAt: "2027-01-01T01:00:00Z",
        }}
        actionsEnabled
      />,
    );
    expect(screen.getByTestId("approval-capability")).toHaveTextContent("app.launch");
    expect(screen.getByTestId("approval-arguments")).toHaveTextContent('"workspace_path": "sora"');
    expect(screen.getByTestId("approval-expiry")).toHaveTextContent("2027-01-01T01:00:00Z");
  });

  it("disables the buttons while a decision is in flight and shows a refusal inline", () => {
    const approval = {
      id: "apr_1",
      title: "Delete old.txt",
      summary: "fs.delete inside the SORA workspace.",
      risk: "R3",
    };
    const { rerender } = render(<ApprovalPanel approval={approval} actionsEnabled pending />);
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
    expect(screen.getByTestId("approval-pending")).toHaveTextContent("Recording your decision");
    expect(screen.getByTestId("approval-panel")).toHaveAttribute("aria-busy", "true");
    expect(screen.queryByTestId("approval-note")).not.toBeInTheDocument();

    rerender(
      <ApprovalPanel
        approval={approval}
        actionsEnabled
        error="This approval is already approved."
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("This approval is already approved.");
    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
    expect(screen.queryByTestId("approval-pending")).not.toBeInTheDocument();
    expect(screen.queryByTestId("approval-note")).not.toBeInTheDocument();
  });
});

describe("ErrorPanel", () => {
  it("shows a concise message, code, recovery hint and recovery actions", async () => {
    const user = userEvent.setup();
    const onAction = vi.fn();
    const onDismiss = vi.fn();
    render(
      <ErrorPanel
        message="Ollama is not running."
        hint="Start Ollama on this PC, then try again."
        errorCode="MODEL_UNAVAILABLE"
        actionLabel="Open conversation"
        onAction={onAction}
        onDismiss={onDismiss}
        testId="boot-error-panel"
      />,
    );

    const panel = screen.getByTestId("boot-error-panel");
    expect(panel).toHaveAttribute("role", "alert");
    expect(screen.getByTestId("error-message")).toHaveTextContent("Ollama is not running.");
    expect(screen.getByTestId("error-hint")).toHaveTextContent("Start Ollama on this PC");
    expect(panel).toHaveTextContent("MODEL_UNAVAILABLE");

    await user.click(screen.getByRole("button", { name: "Open conversation" }));
    expect(onAction).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(onDismiss).toHaveBeenCalledTimes(1);
  });
});

import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

import { SoraApi } from "../lib/api";
import type { WorkflowVersion } from "../lib/types";
import { LocalLibrary } from "./LocalLibrary";
import { TaskExecutionPanel } from "./island/TaskPanel";

it("saves a preference locally and requires confirmation before forgetting it", async () => {
  const api = new SoraApi({ apiBaseUrl: "http://127.0.0.1:8765", token: "test-token" });
  const memory = {
    id: "mem_editor", scope: "", kind: "preference", label: "Editor", value: "VS Code",
    source_id: null, sensitivity: "normal", updated_at: "2027-01-01",
  } as const;
  vi.spyOn(api, "listMemory").mockResolvedValueOnce([]).mockResolvedValueOnce([memory]).mockResolvedValue([]);
  const save = vi.spyOn(api, "saveMemory").mockResolvedValue(memory);
  const forget = vi.spyOn(api, "forgetMemory").mockResolvedValue(undefined);
  const user = userEvent.setup();
  render(<LocalLibrary api={api} activeId="cnv_test" onClose={() => {}} />);
  await screen.findByText("No saved memories.");
  await user.type(screen.getByLabelText("Label"), "Editor");
  await user.type(screen.getByLabelText("Value"), "VS Code");
  await user.click(screen.getByRole("button", { name: "Remember" }));
  expect(save).toHaveBeenCalledWith({
    label: "Editor", value: "VS Code", kind: "preference", conversation_id: null, sensitivity: "normal",
  }, undefined);
  await user.click(await screen.findByText("Editor · preference"));
  await user.click(screen.getByRole("button", { name: "Forget" }));
  expect(forget).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Confirm forget" }));
  expect(forget).toHaveBeenCalledWith("mem_editor");
  await screen.findByText("No saved memories.");
});

it("only offers to run a reviewed, enabled version", async () => {
  const api = new SoraApi({ apiBaseUrl: "http://127.0.0.1:8765", token: "test-token" });
  const candidate: WorkflowVersion = {
    slug: "check", version: 1, draft: { name: "Check docs", plan: { steps: [{ skill: "fs.read_text" }] } },
    pin: {}, review_hash: "a".repeat(64), source_path: "check.md", status: "candidate",
  };
  const enabled: WorkflowVersion = { ...candidate, status: "enabled" };
  vi.spyOn(api, "listMemory").mockResolvedValue([]);
  vi.spyOn(api, "listWorkflows").mockResolvedValueOnce([candidate]).mockResolvedValue([enabled]);
  const review = vi.spyOn(api, "reviewWorkflow").mockResolvedValue(enabled);
  const user = userEvent.setup();
  render(<LocalLibrary api={api} activeId="cnv_test" onClose={() => {}} />);
  await user.click(screen.getByRole("button", { name: /^Workflows$/ }));
  await user.click(await screen.findByText("check v1 · candidate"));
  expect(screen.queryByRole("button", { name: "Run reviewed workflow" })).not.toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Approve and enable this version" }));
  expect(review).toHaveBeenCalledWith(candidate, "enable");
  await screen.findByRole("button", { name: "Run reviewed workflow" });
});

it("pauses and resumes the active task from its execution panel", async () => {
  const api = new SoraApi({ apiBaseUrl: "http://127.0.0.1:8765", token: "test-token" });
  const running = { id: "tsk_live", objective: "Read notes", status: "running", error_message: null };
  const control = vi.spyOn(api, "controlTask")
    .mockResolvedValueOnce({ ...running, status: "paused" })
    .mockResolvedValue(running);
  const user = userEvent.setup();
  render(<TaskExecutionPanel api={api} task={{
    id: running.id, objective: running.objective, skill: "fs.read_text", steps: [], progress: null,
  }} />);
  await user.click(screen.getByRole("button", { name: "Pause task" }));
  expect(control).toHaveBeenCalledWith(running.id, "pause");
  await user.click(await screen.findByRole("button", { name: "Resume task" }));
  expect(control).toHaveBeenCalledWith(running.id, "resume");
});

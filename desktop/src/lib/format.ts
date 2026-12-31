import type { Delivery, Mode, Route } from "./types";

export function modeLabel(mode: Mode | null | undefined): string {
  if (!mode) return "";
  return mode.charAt(0).toUpperCase() + mode.slice(1);
}

export function routeLabel(route: Route | null | undefined): string {
  if (route === "task") return "Task";
  if (route === "converse") return "Conversation";
  return "";
}

const TASK_STATUS_LABELS: Record<string, string> = {
  queued: "Task · queued",
  planning: "Task · planning",
  running: "Task · running",
  awaiting_approval: "Task · awaiting approval",
  paused: "Task · paused",
  completed: "Task · completed",
  failed: "Task · failed",
  blocked: "Task · blocked",
  cancelled: "Task · cancelled",
};

/** Truthful chip for a persisted task message, driven only by its delivery. */
export function taskDeliveryLabel(delivery: Delivery | null | undefined): string {
  if (!delivery) return "Task";
  if (delivery.task_execution_enabled === false) return "Task captured · not executed";
  const status = delivery.task_status;
  if (typeof status === "string" && TASK_STATUS_LABELS[status]) return TASK_STATUS_LABELS[status];
  return "Task";
}

export function formatClock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

export function formatWhen(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  const now = new Date();
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) {
    return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }
  return date.toLocaleDateString([], { month: "short", day: "numeric" });
}

export function makeClientMessageId(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `msg-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

import { afterEach, describe, expect, it, vi } from "vitest";

import {
  applyRuntimeTheme,
  createIslandWindowController,
  focusIslandWindow,
  getStartupState,
  ISLAND_HOTKEY_HINT,
  ISLAND_SHORTCUT,
  isTauriRuntime,
  listenTrayActions,
  positionIslandWindow,
  registerGlobalIslandShortcut,
  setStartupEnabled,
  startIslandDrag,
} from "./desktop";

afterEach(() => {
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
  delete document.documentElement.dataset.runtime;
});

describe("desktop helpers in a plain browser", () => {
  it("detects the runtime and marks the document for CSS", () => {
    expect(isTauriRuntime()).toBe(false);
    expect(applyRuntimeTheme()).toBe("browser");
    expect(document.documentElement.dataset.runtime).toBe("browser");

    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    expect(isTauriRuntime()).toBe(true);
    expect(applyRuntimeTheme()).toBe("tauri");
    expect(document.documentElement.dataset.runtime).toBe("tauri");
  });

  it("exposes the documented wake shortcut", () => {
    expect(ISLAND_SHORTCUT).toBe("CommandOrControl+Shift+Space");
    expect(ISLAND_HOTKEY_HINT).toBe("Ctrl+Shift+Space");
  });

  it("makes every native action a safe no-op outside Tauri", async () => {
    const cleanupShortcut = await registerGlobalIslandShortcut(vi.fn());
    const cleanupTray = await listenTrayActions(vi.fn());
    expect(cleanupShortcut).toBeTypeOf("function");
    expect(cleanupTray).toBeTypeOf("function");
    expect(() => cleanupShortcut()).not.toThrow();
    expect(() => cleanupTray()).not.toThrow();

    await expect(focusIslandWindow()).resolves.toBeUndefined();
    await expect(startIslandDrag()).resolves.toBeUndefined();
    await expect(positionIslandWindow(420, 116)).resolves.toBeNull();
    await expect(createIslandWindowController(420, 116)).resolves.toBeNull();
    await expect(getStartupState()).resolves.toEqual({ available: false, enabled: false });
    await expect(setStartupEnabled(true)).rejects.toThrow(
      "Windows startup is only available in the SORA desktop app.",
    );
  });
});

/**
 * Tauri desktop integration helpers. Every function is a safe no-op in a
 * plain browser so the same bundle can be previewed with Vite.
 */

export const ISLAND_SHORTCUT = "CommandOrControl+Shift+Space";
export const ISLAND_HOTKEY_HINT = "Ctrl+Shift+Space";

export function isTauriRuntime(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}

/** Mark the document so CSS can distinguish the transparent Tauri window from browser preview. */
export function applyRuntimeTheme(): "tauri" | "browser" {
  const runtime = isTauriRuntime() ? "tauri" : "browser";
  if (typeof document !== "undefined") {
    document.documentElement.dataset.runtime = runtime;
  }
  return runtime;
}

type Cleanup = () => void;

/**
 * Register the global wake shortcut inside the Tauri shell. The browser
 * fallback is a plain window key listener handled by useIslandHotkey.
 */
export async function registerGlobalIslandShortcut(handler: () => void): Promise<Cleanup> {
  if (!isTauriRuntime()) return () => {};
  try {
    const { register, unregister } = await import("@tauri-apps/plugin-global-shortcut");
    await register(ISLAND_SHORTCUT, (event) => {
      if (event.state !== "Pressed") return;
      handler();
      // The global shortcut may be pressed while another app has focus.
      void focusIslandWindow();
    });
    return () => {
      void unregister(ISLAND_SHORTCUT).catch(() => {});
    };
  } catch (error) {
    console.warn("SORA: global shortcut could not be registered", error);
    return () => {};
  }
}

export async function focusIslandWindow(): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    await getCurrentWindow().setFocus();
  } catch {
    // Focus is best effort.
  }
}

/** Begin a native window drag from a designated island region. */
export async function startIslandDrag(): Promise<void> {
  if (!isTauriRuntime()) return;
  try {
    const { getCurrentWindow } = await import("@tauri-apps/api/window");
    await getCurrentWindow().startDragging();
  } catch {
    // Dragging is best effort.
  }
}

export type TrayAction = "wake" | "hide";

/**
 * Subscribe to Wake / Hide commands coming from the Windows tray menu and
 * tray icon. The tray lives in the Rust shell; this only relays intents so
 * the core's presence state machine stays the single owner of the island.
 */
export async function listenTrayActions(
  handler: (action: TrayAction) => void,
): Promise<Cleanup> {
  if (!isTauriRuntime()) return () => {};
  try {
    const { listen } = await import("@tauri-apps/api/event");
    return await listen<string>("sora://tray", (event) => {
      if (event.payload === "wake" || event.payload === "hide") {
        handler(event.payload);
      }
    });
  } catch (error) {
    console.warn("SORA: tray actions are unavailable", error);
    return () => {};
  }
}

export interface StartupState {
  available: boolean;
  enabled: boolean;
}

export async function getStartupState(): Promise<StartupState> {
  if (!isTauriRuntime()) return { available: false, enabled: false };
  try {
    const { isEnabled } = await import("@tauri-apps/plugin-autostart");
    return { available: true, enabled: await isEnabled() };
  } catch {
    return { available: false, enabled: false };
  }
}

export async function setStartupEnabled(enabled: boolean): Promise<boolean> {
  if (!isTauriRuntime()) throw new Error("Windows startup is only available in the SORA desktop app.");
  const { enable, disable } = await import("@tauri-apps/plugin-autostart");
  if (enabled) await enable();
  else await disable();
  const { isEnabled } = await import("@tauri-apps/plugin-autostart");
  return isEnabled();
}

interface Anchor {
  /** Horizontal centre of the island window in logical screen coordinates. */
  x: number;
  /** Top edge of the island window in logical screen coordinates. */
  y: number;
}

/**
 * Position the native island window flush against the top centre of the
 * primary monitor. A notch is screen chrome, not a draggable floating window.
 */
export async function positionIslandWindow(width: number, height: number): Promise<Anchor | null> {
  if (!isTauriRuntime()) return null;
  try {
    const api = await import("@tauri-apps/api/window");
    const { getCurrentWindow, LogicalPosition, LogicalSize } = api;
    const win = getCurrentWindow();
    const primary = await api.primaryMonitor();
    const fallback = primary ?? (await api.currentMonitor());
    if (!fallback) return null;

    const primaryPos = fallback.position.toLogical(fallback.scaleFactor);
    const primarySize = fallback.size.toLogical(fallback.scaleFactor);
    const anchor: Anchor = {
      x: primaryPos.x + primarySize.width / 2,
      y: primaryPos.y,
    };

    await win.setSize(new LogicalSize(Math.max(1, Math.round(width)), Math.max(1, Math.round(height))));
    await win.setPosition(
      new LogicalPosition(Math.round(anchor.x - width / 2), Math.round(anchor.y)),
    );
    return anchor;
  } catch (error) {
    console.warn("SORA: could not position the island window", error);
    return null;
  }
}

export interface IslandWindowController {
  /** Resize the notch while keeping it fixed to the top-centre anchor. */
  applySize(width: number, height: number): Promise<void>;
}

/** Create the native window controller. Returns null outside Tauri. */
export async function createIslandWindowController(
  initialWidth: number,
  initialHeight: number,
): Promise<IslandWindowController | null> {
  if (!isTauriRuntime()) return null;
  const { getCurrentWindow, LogicalPosition, LogicalSize } = await import("@tauri-apps/api/window");
  const win = getCurrentWindow();
  let anchor = await positionIslandWindow(initialWidth, initialHeight);
  try {
    // The window is created hidden so it only appears once positioned.
    await win.show();
  } catch {
    // Show is best effort.
  }
  if (!anchor) return null;
  const applySize = async (width: number, height: number) => {
    const w = Math.max(1, Math.round(width));
    const h = Math.max(1, Math.round(height));
    try {
      await win.setSize(new LogicalSize(w, h));
      if (anchor) {
        await win.setPosition(
          new LogicalPosition(Math.round(anchor.x - w / 2), Math.round(anchor.y)),
        );
      }
    } catch (error) {
      console.warn("SORA: could not resize the island window", error);
    }
  };

  return { applySize };
}

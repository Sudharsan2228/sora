import { useEffect, useRef, type RefObject } from "react";

import { createIslandWindowController, type IslandWindowController } from "./desktop";

/** Small invisible footprint kept while the island is dormant. */
const HIDDEN_SIZE = { width: 240, height: 64 } as const;
/** Transparent margin around the visible island (matches .island-stage padding). */
const WINDOW_PADDING = 24;
const HIDDEN_DELAY_MS = 220;

/**
 * Keeps the native Tauri window the same size as the visible island, so the
 * transparent window never blocks the desktop more than the island itself.
 * In a browser (no Tauri runtime) this hook does nothing.
 */
export function useIslandWindow(
  islandRef: RefObject<HTMLElement | null>,
  presentation: string,
): void {
  const controllerRef = useRef<IslandWindowController | null>(null);
  const hidden = presentation === "hidden";

  useEffect(() => {
    let cancelled = false;
    let cleanup: (() => void) | undefined;

    void (async () => {
      const controller = await createIslandWindowController(420, 116);
      if (cancelled) {
        return;
      }
      controllerRef.current = controller;
      if (controller) {
        cleanup = await controller.watchDrags();
      }
    })();

    return () => {
      cancelled = true;
      controllerRef.current = null;
      cleanup?.();
    };
  }, []);

  useEffect(() => {
    const apply = () => {
      const controller = controllerRef.current;
      if (!controller) return;
      const el = islandRef.current;
      if (hidden || !el) {
        void controller.applySize(HIDDEN_SIZE.width, HIDDEN_SIZE.height);
        return;
      }
      const rect = el.getBoundingClientRect();
      if (rect.width < 1 || rect.height < 1) {
        void controller.applySize(HIDDEN_SIZE.width, HIDDEN_SIZE.height);
        return;
      }
      void controller.applySize(
        Math.ceil(rect.width) + WINDOW_PADDING,
        Math.ceil(rect.height) + WINDOW_PADDING,
      );
    };

    if (hidden) {
      // Let the collapse animation finish before shrinking the window.
      const timer = window.setTimeout(apply, HIDDEN_DELAY_MS);
      return () => window.clearTimeout(timer);
    }

    const el = islandRef.current;
    if (!el || typeof ResizeObserver === "undefined") {
      // The controller may still be starting; try once on the next frame.
      const frame = window.requestAnimationFrame(apply);
      return () => window.cancelAnimationFrame(frame);
    }

    let frame = 0;
    const schedule = () => {
      window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(apply);
    };
    const observer = new ResizeObserver(schedule);
    observer.observe(el);
    schedule();
    return () => {
      window.cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [islandRef, presentation, hidden]);
}

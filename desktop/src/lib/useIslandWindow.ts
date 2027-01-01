import { useEffect, useRef, type RefObject } from "react";

import { createIslandWindowController, type IslandWindowController } from "./desktop";

/** Minimal invisible footprint kept while the island is dormant. */
const HIDDEN_SIZE = { width: 160, height: 8 } as const;
/** Side + bottom breathing room; the top edge is deliberately flush. */
const WINDOW_PADDING_X = 24;
const WINDOW_PADDING_Y = 16;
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

    void (async () => {
      const controller = await createIslandWindowController(420, 116);
      if (cancelled) {
        return;
      }
      controllerRef.current = controller;
    })();

    return () => {
      cancelled = true;
      controllerRef.current = null;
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
        Math.ceil(rect.width) + WINDOW_PADDING_X,
        Math.ceil(rect.height) + WINDOW_PADDING_Y,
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

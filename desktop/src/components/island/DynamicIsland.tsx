import { AnimatePresence, MotionConfig, motion, useReducedMotion } from "framer-motion";
import { forwardRef, type ReactNode } from "react";
import type { IslandPresentation } from "../../lib/island";
import type { AgentState } from "../../lib/types";

interface DynamicIslandProps {
  presentation: IslandPresentation;
  agentState: AgentState | null;
  /** Stable key so a live conversation is not remounted during state changes. */
  contentKey: string;
  children: ReactNode;
}

const EXPANDED: ReadonlySet<IslandPresentation> = new Set<IslandPresentation>([
  "conversation",
  "task",
  "approval",
  "error",
  "boot-error",
]);

/**
 * The Dynamic Island shell: a near-black, glassy, fully rounded container that
 * materialises from the top of the screen, expands with a spring layout
 * animation when the content changes, and contracts on exit. The actual
 * surfaces (compact pill, conversation panel, task panel, approval, error)
 * are separate components rendered as children.
 */
export const DynamicIsland = forwardRef<HTMLDivElement, DynamicIslandProps>(
  function DynamicIsland({ presentation, agentState, contentKey, children }, ref) {
    const reducedMotion = useReducedMotion();
    const visible = presentation !== "hidden";
    const expanded = EXPANDED.has(presentation);

    const enter = reducedMotion ?
       { opacity: 0 }
      : { opacity: 0, scale: 0.72, y: -14, filter: "blur(6px)" };
    const shown = reducedMotion ?
       { opacity: 1 }
      : { opacity: 1, scale: 1, y: 0, filter: "blur(0px)" };
    const leave = reducedMotion ?
       { opacity: 0 }
      : { opacity: 0, scale: 0.72, y: -10, filter: "blur(6px)" };

    return (
      <MotionConfig reducedMotion="user">
        <div
          className="island-stage"
          data-presentation={presentation}
          data-testid="island-stage"
        >
          <AnimatePresence initial={false}>
            {visible && (
              <motion.div
                key="island"
                ref={ref}
                layout
                className="island"
                data-testid="island"
                data-presentation={presentation}
                data-state={agentState ?? "boot"}
                data-expanded={expanded ? "true" : "false"}
                initial={enter}
                animate={shown}
                exit={leave}
                transition={
                  reducedMotion ?
                     { duration: 0.12 }
                    : { type: "spring", stiffness: 440, damping: 34, mass: 0.8 }
                }
              >
                <motion.div
                  key={contentKey}
                  className="island__content"
                  initial={{ opacity: 0 }}
                  animate={{ opacity: 1 }}
                  transition={{ duration: reducedMotion ? 0 : 0.18, ease: "easeOut" }}
                >
                  {children}
                </motion.div>
              </motion.div>
            )}
          </AnimatePresence>
        </div>
      </MotionConfig>
    );
  },
);

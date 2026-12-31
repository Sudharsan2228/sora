import type { TaskDetail, TaskStep, TaskStepStatus } from "../../lib/types";
import { CheckIcon, CloseIcon, SparkIcon } from "../Icons";
import { SoraMark } from "./SoraMark";

interface TaskExecutionPanelProps {
  task: TaskDetail | null;
}

const STEP_LABEL: Record<TaskStepStatus, string> = {
  pending: "Pending",
  active: "In progress",
  done: "Done",
  failed: "Failed",
  skipped: "Skipped",
};

function resolveProgress(task: TaskDetail): { completed: number; total: number } | null {
  if (task.progress && task.progress.total > 0) {
    return {
      completed: Math.min(task.progress.completed, task.progress.total),
      total: task.progress.total,
    };
  }
  if (task.steps.length > 0) {
    const completed = task.steps.filter((step) => step.status === "done").length;
    return { completed, total: task.steps.length };
  }
  return null;
}

function StepGlyph({ step, index }: { step: TaskStep; index: number }) {
  if (step.status === "done") {
    return (
      <span className="task-step__glyph task-step__glyph--done" aria-hidden="true">
        <CheckIcon />
      </span>
    );
  }
  if (step.status === "failed") {
    return (
      <span className="task-step__glyph task-step__glyph--failed" aria-hidden="true">
        <CloseIcon />
      </span>
    );
  }
  if (step.status === "active") {
    return (
      <span className="task-step__glyph task-step__glyph--active" aria-hidden="true">
        <i />
      </span>
    );
  }
  return (
    <span className="task-step__glyph task-step__glyph--pending" aria-hidden="true">
      {index + 1}
    </span>
  );
}

/**
 * EXECUTING — expanded rounded rectangular task panel showing the current
 * task, the active skill, execution steps and real progress reported by the
 * core in `presence.detail.task`. It never invents steps: if the task engine
 * has not sent details yet it says so.
 */
export function TaskExecutionPanel({ task }: TaskExecutionPanelProps) {
  const progress = task ? resolveProgress(task) : null;
  const percent = progress && progress.total > 0 ?
     Math.round((progress.completed / progress.total) * 100)
    : 0;

  return (
    <section
      className="island-panel task-panel"
      data-testid="task-panel"
      aria-label="SORA task execution"
    >
      <header className="island-panel__head" data-island-drag>
        <div className="island-panel__id">
          <SoraMark state="executing" size="md" />
          <div className="island-panel__titles">
            <span className="island-panel__name">SORA</span>
            <span className="island-panel__state" data-testid="agent-state-label">
              <span className="state-dot state-dot--executing" aria-hidden="true" />
              Executing task
            </span>
          </div>
        </div>
        <span className="chip chip--busy">
          <span className="chip__dot" aria-hidden="true" />
          Task running
        </span>
      </header>

      {!task ? (
        <p className="task-panel__empty" data-testid="task-empty">
          The task engine has not reported any task details yet.
        </p>
      ) : (
        <div className="task-panel__body">
          <div className="task-panel__objective">
            <span className="micro">Current task</span>
            <h2 data-testid="task-objective">{task.objective}</h2>
          </div>

          <div className="task-panel__skill">
            <span className="micro">Active skill</span>
            <span className="skill-chip" data-testid="task-skill">
              <SparkIcon />
              {task.skill ?? "No skill assigned"}
            </span>
          </div>

          {progress && (
            <div className="task-progress">
              <div className="task-progress__meta">
                <span className="micro">Progress</span>
                <span className="task-progress__count" data-testid="task-progress-count">
                  {progress.completed} of {progress.total} steps · {percent}%
                </span>
              </div>
              <div
                className="task-progress__track"
                role="progressbar"
                aria-label="Task progress"
                aria-valuemin={0}
                aria-valuemax={progress.total}
                aria-valuenow={progress.completed}
              >
                <span className="task-progress__fill" style={{ width: `${percent}%` }} />
              </div>
            </div>
          )}

          <div className="task-panel__steps">
            <span className="micro">Execution steps</span>
            {task.steps.length === 0 ? (
              <p className="task-panel__empty">No steps have been planned yet.</p>
            ) : (
              <ol className="task-steps" data-testid="task-steps">
                {task.steps.map((step, index) => (
                  <li
                    key={`${index}-${step.title}`}
                    className={`task-step task-step--${step.status}`}
                    data-status={step.status}
                    aria-current={step.status === "active" ? "step" : undefined}
                  >
                    <StepGlyph step={step} index={index} />
                    <span className="task-step__title">{step.title}</span>
                    <span className="task-step__status">{STEP_LABEL[step.status]}</span>
                  </li>
                ))}
              </ol>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

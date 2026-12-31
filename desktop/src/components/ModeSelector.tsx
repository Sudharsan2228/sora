import { MODES, MODE_LABELS, type ModeOverride } from "../lib/types";

const OPTIONS: { value: ModeOverride; label: string }[] = [
  { value: "auto", label: "Auto" },
  ...MODES.map((mode) => ({ value: mode, label: MODE_LABELS[mode] })),
];

interface ModeSelectorProps {
  override: ModeOverride;
  disabled?: boolean;
  pending?: boolean;
  onChange: (value: ModeOverride) => void;
}

export function ModeSelector({ override, disabled = false, pending = false, onChange }: ModeSelectorProps) {
  const hint =
    override === "auto" ?
       "Auto — the model proposes, the controller resolves"
      : `Manual override — ${MODE_LABELS[override]} wins every turn`;

  return (
    <div className="mode-bar">
      <div className="mode-bar__intro">
        <span className="micro">Personality mode</span>
        <span className="mode-bar__hint">{hint}</span>
      </div>
      <div
        className="mode-group"
        role="radiogroup"
        aria-label="Personality mode"
        aria-busy={pending || undefined}
      >
        {OPTIONS.map((option) => {
          const checked = option.value === override;
          return (
            <button
              key={option.value}
              type="button"
              role="radio"
              aria-checked={checked}
              className={`mode-chip${checked ? " mode-chip--active" : ""}`}
              disabled={disabled || pending}
              onClick={() => {
                if (!checked) onChange(option.value);
              }}
            >
              {option.label}
            </button>
          );
        })}
      </div>
    </div>
  );
}

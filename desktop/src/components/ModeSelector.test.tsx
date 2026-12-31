import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ModeSelector } from "./ModeSelector";

describe("ModeSelector", () => {
  it("renders Auto and all five personality modes with Auto checked", () => {
    render(<ModeSelector override="auto" onChange={vi.fn()} />);
    const radios = screen.getAllByRole("radio");
    expect(radios.map((radio) => radio.textContent)).toEqual([
      "Auto",
      "Casual",
      "Focus",
      "Supportive",
      "Excited",
      "Explanation",
    ]);
    expect(screen.getByRole("radio", { name: "Auto" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText(/Auto — the model proposes, the controller resolves/)).toBeInTheDocument();
  });

  it("reports a change only when a different option is chosen", async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<ModeSelector override="auto" onChange={onChange} />);

    await user.click(screen.getByRole("radio", { name: "Focus" }));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith("focus");

    await user.click(screen.getByRole("radio", { name: "Auto" }));
    expect(onChange).toHaveBeenCalledTimes(1);
  });

  it("explains an active override and disables chips while a change is pending", () => {
    const { rerender } = render(<ModeSelector override="supportive" onChange={vi.fn()} />);
    expect(screen.getByRole("radio", { name: "Supportive" })).toHaveAttribute("aria-checked", "true");
    expect(screen.getByText(/Manual override — Supportive wins every turn/)).toBeInTheDocument();

    rerender(<ModeSelector override="supportive" onChange={vi.fn()} pending />);
    expect(screen.getByRole("radiogroup")).toHaveAttribute("aria-busy", "true");
    for (const radio of screen.getAllByRole("radio")) {
      expect(radio).toBeDisabled();
    }
  });
});

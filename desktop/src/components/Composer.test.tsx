import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Composer } from "./Composer";

describe("Composer", () => {
  it("submits on Enter and on the Send button", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    render(<Composer value="Hello Sora" onChange={vi.fn()} onSubmit={onSubmit} busy={false} sending={false} maxChars={100} />);

    const textarea = screen.getByLabelText("Message Sora");
    await user.click(textarea);
    await user.keyboard("{Enter}");
    expect(onSubmit).toHaveBeenCalledTimes(1);
    expect(onSubmit).toHaveBeenCalledWith("Hello Sora");

    await user.click(screen.getByRole("button", { name: "Send message" }));
    expect(onSubmit).toHaveBeenCalledTimes(2);
  });

  it("inserts a newline with Shift+Enter instead of submitting", async () => {
    const user = userEvent.setup();
    const onSubmit = vi.fn();
    const onChange = vi.fn();
    render(<Composer value="Line one" onChange={onChange} onSubmit={onSubmit} busy={false} sending={false} maxChars={100} />);

    await user.click(screen.getByLabelText("Message Sora"));
    await user.keyboard("{Shift>}{Enter}{/Shift}");
    expect(onSubmit).not.toHaveBeenCalled();
    expect(onChange).toHaveBeenCalled();
  });

  it("refuses to submit whitespace-only messages and disables the button", () => {
    render(<Composer value={"   \n  "} onChange={vi.fn()} onSubmit={vi.fn()} busy={false} sending={false} maxChars={100} />);
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
  });

  it("disables input while a turn is active or a send is in flight", () => {
    const { rerender } = render(<Composer value="Hello" onChange={vi.fn()} onSubmit={vi.fn()} busy sending={false} maxChars={100} />);
    expect(screen.getByLabelText("Message Sora")).toBeDisabled();
    expect(screen.getByLabelText("Message Sora")).toHaveAttribute("placeholder", "Sora is responding…");
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();

    rerender(<Composer value="Hello" onChange={vi.fn()} onSubmit={vi.fn()} busy={false} sending maxChars={100} />);
    expect(screen.getByLabelText("Message Sora")).toBeDisabled();
  });

  it("blocks messages over the character limit and announces why", () => {
    render(<Composer value={"x".repeat(21)} onChange={vi.fn()} onSubmit={vi.fn()} busy={false} sending={false} maxChars={20} />);
    expect(screen.getByRole("button", { name: "Send message" })).toBeDisabled();
    expect(screen.getByText("21 / 20")).toHaveClass("composer__count--over");
    expect(screen.getByRole("status")).toHaveTextContent("Message is too long. Limit is 20 characters.");
  });

  it("states the real scope of the enabled capabilities", () => {
    render(<Composer value="" onChange={vi.fn()} onSubmit={vi.fn()} busy={false} sending={false} maxChars={8000} />);
    expect(screen.getByLabelText("Message Sora")).toBeEnabled();
    expect(
      screen.getByText(/Tasks are limited to approval-gated workspace file skills — voice and full computer control are not enabled/),
    ).toBeInTheDocument();
  });
});

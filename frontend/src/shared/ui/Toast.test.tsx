/** @vitest-environment jsdom */
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider, useToast } from "./Toast";

// A resize observer the test can fire, and a stack height the test controls (jsdom has no layout).
let fire: () => void = () => undefined;
let stackHeight = 0;

function install() {
  class ManualObserver {
    constructor(private readonly callback: ResizeObserverCallback) {
      fire = () => this.callback([], this as unknown as ResizeObserver);
    }
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  vi.stubGlobal("ResizeObserver", ManualObserver);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockImplementation(function (this: HTMLElement) {
    return this.classList.contains("toasts") ? stackHeight : 0;
  });
}

function Trigger() {
  const toast = useToast();
  return <button type="button" onClick={() => toast.show({ tone: "success", title: "Upload complete", duration: 0 })}>Notify</button>;
}

const reserved = () => document.documentElement.style.getPropertyValue("--toast-stack");

describe("ToastProvider", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    stackHeight = 0;
  });

  it("reserves room for open notifications so they never hide a focused control (WCAG 2.4.11)", async () => {
    install();
    const user = userEvent.setup();
    render(<ToastProvider><Trigger /></ToastProvider>);
    expect(reserved()).toBe("");

    await user.click(screen.getByRole("button", { name: "Notify" }));
    stackHeight = 96;
    act(() => fire());
    expect(reserved()).toBe("120px"); // the stack plus its offset from the viewport edge

    await user.click(screen.getByRole("button", { name: "Dismiss notification" }));
    stackHeight = 0;
    act(() => fire());
    expect(reserved()).toBe("");
  });

  it("releases the reserved room when it unmounts", () => {
    install();
    const { unmount } = render(<ToastProvider><Trigger /></ToastProvider>);
    stackHeight = 80;
    act(() => fire());
    expect(reserved()).toBe("104px");
    unmount();
    expect(reserved()).toBe("");
  });
});

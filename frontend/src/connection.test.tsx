import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConnectionBanner } from "./connection";

afterEach(() => vi.useRealTimers());

describe("ConnectionBanner", () => {
  it("is silent while online, announces going offline, then coming back", () => {
    vi.useFakeTimers();
    render(<ConnectionBanner />);
    const region = screen.getByRole("status");
    expect(region.textContent).toBe("");
    act(() => void window.dispatchEvent(new Event("offline")));
    expect(region.textContent).toMatch(/you're offline/i);
    act(() => void window.dispatchEvent(new Event("online")));
    expect(region.textContent).toMatch(/back online/i);
    act(() => void vi.advanceTimersByTime(4100));
    expect(region.textContent).toBe("");
  });
});

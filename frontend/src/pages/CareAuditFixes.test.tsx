// Care-side end-to-end audit fixes (docs/Reports/CARE_SIDE_FULL_E2E_AUDIT.md, 2026-11-04): the
// hospital clearance safeguard, patient-reported refills kept apart from verified supply, the
// time before therapy, and help with the health plan as its own request.
import { render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ThemeProvider } from "../theme";
import { ConsultForm, REQUEST_LABEL } from "./HealthForms";
import { GateChecks } from "./NbaDetail";
import { CoverageTimeline } from "./Patients";

beforeEach(() => {
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
});

it("F-03: a patient recommendation shows the hospital clearance as its own safeguard", () => {
  const { unmount } = render(<GateChecks gate={{ codes: ["care_clearance_missing"] }} patient />);
  expect(screen.getByText("Hospital clearance: Fails")).toBeTruthy();
  expect(screen.getByText("Not cleared by the hospital for the patient's place")).toBeTruthy();
  // MLR approval does not stand in for the hospital.
  expect(screen.getByText("MLR approval: Passes")).toBeTruthy();
  unmount();
  render(<GateChecks gate={{ codes: [] }} patient />);
  expect(screen.getByText("Hospital clearance: Passes")).toBeTruthy();
});

it("F-03: an HCP recommendation has no hospital clearance row", () => {
  render(<GateChecks gate={{ codes: [] }} patient={false} />);
  expect(screen.queryByText(/Hospital clearance/)).toBeNull();
});

const asOf = new Date().toISOString().slice(0, 10);
const daysAgo = (n: number) => new Date(Date.now() - n * 86_400_000).toISOString().slice(0, 10);

it("F-05: a patient-reported refill is marked apart and supplies nothing", () => {
  const fills = [
    { fill_date: daysAgo(80), days_supply: 30, verified: true, source: "claims" },
    { fill_date: daysAgo(10), days_supply: 30, verified: false, source: "patient" },
  ];
  const { container } = render(
    <ThemeProvider>
      <CoverageTimeline fills={fills} asOf={asOf} />
    </ThemeProvider>,
  );
  expect(container.querySelector(`[title^="Patient-reported refill"]`)).toBeTruthy();
  expect(screen.getByText("Patient-reported, not confirmed")).toBeTruthy();
  // Only the verified fill draws covered medicine.
  expect(container.querySelectorAll(`[title^="Covered "]`)).toHaveLength(1);
  expect(container.querySelectorAll(`[title^="Filled "]`)).toHaveLength(1);
});

it("F-08: the time before therapy started is shaded, not shown as a gap", () => {
  const { container } = render(
    <ThemeProvider>
      <CoverageTimeline fills={[{ fill_date: daysAgo(40), days_supply: 30, verified: true }]} asOf={asOf} therapyStart={daysAgo(40)} />
    </ThemeProvider>,
  );
  expect(container.querySelector(`[title^="Before the therapy started"]`)).toBeTruthy();
  expect(screen.getByText("Before therapy")).toBeTruthy();
  expect(screen.queryByText("Patient-reported, not confirmed")).toBeNull();
});

it("F-14: help with the health plan is a request of its own, worded for it", () => {
  expect(REQUEST_LABEL.plan_help).toBe("Help with the health plan");
  render(<ConsultForm onSubmit={() => {}} busy={false} error={null} label="What help do you need with your plan?" hint="Your care manager sets up the plan." />);
  expect(screen.getByText("What help do you need with your plan?")).toBeTruthy();
  expect(screen.getByText("Your care manager sets up the plan.")).toBeTruthy();
  expect(screen.queryByText(/arranges the right healthcare professional/)).toBeNull();
});

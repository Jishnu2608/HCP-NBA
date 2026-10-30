// The safeguards on a recommendation page (BIZ-04, 2026-10-31): an HCP recommendation shows the
// HCP's contact preferences, never "no consent model".
import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { GateChecks } from "./NbaDetail";

it.each([
  [[], "Contact preferences: Passes", "No opt-out on this channel"],
  [["hcp_opted_out"], "Contact preferences: Fails", "The HCP opted out of contact on this channel"],
  [["hcp_opt_in_missing"], "Contact preferences: Fails", "Needs the HCP's opt-in where they practise"],
])("an HCP recommendation with codes %j shows the contact preferences", (codes, state, note) => {
  render(<GateChecks gate={{ codes }} patient={false} />);
  expect(screen.getByText(state)).toBeTruthy();
  expect(screen.getByText(note)).toBeTruthy();
  expect(screen.queryByText(/No consent model/)).toBeNull();
});

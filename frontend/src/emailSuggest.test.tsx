import { describe, expect, it } from "vitest";
import { suggestEmail } from "./emailSuggest";

describe("suggestEmail", () => {
  it.each([
    ["jo@gmial.com", "jo@gmail.com"],
    ["jo@gmai.com", "jo@gmail.com"],
    ["jo@gmail.con", "jo@gmail.com"],
    ["jo@gmail", "jo@gmail.com"],
    ["jo@outlok.com", "jo@outlook.com"],
    ["jo@hotmial.com", "jo@hotmail.com"],
    ["jo@yaho.com", "jo@yahoo.com"],
    ["jo@icloud.co", "jo@icloud.com"],
    ["Jo.Smith@GMIAL.COM", "Jo.Smith@gmail.com"],
    ["jo@clinic-group.con", "jo@clinic-group.com"],
    ["jo@hospital.ogr", "jo@hospital.org"],
  ])("%s -> %s", (typed, expected) => {
    expect(suggestEmail(typed)).toBe(expected);
  });

  it.each([
    "jo@gmail.com",
    "jo@outlook.com",
    "jo@gmx.com",
    "jo@nba.demo",
    "jo@example.org",
    "jo@apollohospitals.com",
    "jo@ibm.com",
    "jo@mail.ru",
    "jo@company.co",
    "jo@",
    "@gmail.com",
    "not an email",
    "",
  ])("no suggestion for %s", (typed) => {
    expect(suggestEmail(typed)).toBeNull();
  });
});

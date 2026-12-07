import { describe, expect, it } from "vitest";

import { fmt } from "./states";

describe("fmt", () => {
  it("shows UTC instants in Asia/Kolkata", () => {
    // 18:30 UTC is 00:00 IST the next day
    expect(fmt.time("2026-09-01T18:30:00Z")).toMatch(/2 Sep\w* 2026/);
    expect(fmt.hour("2026-09-01T18:30:00Z")).toMatch(/12:00/);
  });
  it("shows a dash for missing values", () => {
    expect(fmt.time(null)).toBe("–");
    expect(fmt.num(undefined)).toBe("–");
    expect(fmt.pct(null)).toBe("–");
  });
});

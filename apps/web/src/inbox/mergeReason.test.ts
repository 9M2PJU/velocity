import { describe, expect, it } from "vitest";
import { mergeReasonText } from "./mergeReason.js";

describe("mergeReasonText", () => {
  it("turns the resolver's reason codes into sentences", () => {
    expect(mergeReasonText("multiple_canonicals")).toBe(
      "One ID is attached to two records",
    );
    expect(mergeReasonText("conflicting_imo")).toBe(
      "The records carry different IMO numbers",
    );
    expect(mergeReasonText("conflicting_icao24")).toBe(
      "The records carry different ICAO24 addresses",
    );
  });

  it("never shows a raw snake_case code for one it does not know", () => {
    expect(mergeReasonText("alias_points_elsewhere")).toBe(
      "Alias points elsewhere",
    );
    expect(mergeReasonText("")).toBe("Possible duplicate");
  });
});

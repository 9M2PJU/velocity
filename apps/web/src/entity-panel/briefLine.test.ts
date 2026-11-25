import { describe, expect, it } from "vitest";
import { emptyBriefLine } from "./briefLine.js";

describe("emptyBriefLine", () => {
  it("says loading only until the first answer or refusal", () => {
    expect(emptyBriefLine(false, undefined)).toBe(
      "No cross-domain incidents (loading…).",
    );
    expect(emptyBriefLine(true, undefined)).toBe("No cross-domain incidents.");
  });

  it("names a refusal with its status instead of loading forever", () => {
    // A keyless box without ALLOW_UNAUTHENTICATED answers /api/intel/brief 503.
    expect(emptyBriefLine(false, 503)).toBe(
      "Incident brief unavailable (HTTP 503).",
    );
    expect(emptyBriefLine(false, null)).toBe(
      "Incident brief unavailable (no answer from the server).",
    );
  });

  it("keeps an earlier brief's empty line when a later poll fails", () => {
    expect(emptyBriefLine(true, 503)).toBe("No cross-domain incidents.");
  });
});

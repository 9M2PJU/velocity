import { describe, expect, it } from "vitest";
import { nodeLabel } from "./PipelineView.js";

describe("pipeline node labels", () => {
  it("keeps a name that fits its box whole", () => {
    expect(nodeLabel("military_by_country", true)).toBe("military_by_country");
    expect(nodeLabel("ref_country_indicators", true)).toBe(
      "ref_country_indicators",
    );
    expect(nodeLabel("Military airfields", false)).toBe("Military airfields");
  });

  it("cuts only what would overflow, to the box's width", () => {
    expect(nodeLabel("ref_country_osint_resources", true)).toBe(
      "ref_country_osint_res…",
    );
    expect(nodeLabel("Scheduled airports by country", false)).toHaveLength(20);
  });
});

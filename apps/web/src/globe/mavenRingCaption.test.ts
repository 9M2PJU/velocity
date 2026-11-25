// The Data tab's anchorage and range-ring captions are drawn only within
// CLOSE_IN_CAPTIONS: from a regional height they printed over each other and
// over the globe's "Detection AOI" label.
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";
import { CLOSE_IN_CAPTIONS } from "./MavenMap.js";

const here = path.dirname(fileURLToPath(import.meta.url));
const src = readFileSync(path.join(here, "MavenMap.tsx"), "utf8");

describe("range-ring caption", () => {
  it("hides from the regional heights where it lands on the anchorage label", () => {
    expect(CLOSE_IN_CAPTIONS.near).toBe(0);
    expect(CLOSE_IN_CAPTIONS.far).toBeLessThan(4_000_000); // the Europe view
    expect(CLOSE_IN_CAPTIONS.far).toBeGreaterThan(500_000); // still shows up close
  });

  it("is the condition on both captions", () => {
    for (const marker of ["RANGE RING 25 KM", 'text: "Anchorage"']) {
      const i = src.indexOf(marker);
      expect(i).toBeGreaterThan(0);
      expect(src.slice(i, i + 600)).toContain(
        "distanceDisplayCondition: CLOSE_IN_CAPTIONS",
      );
    }
  });
});

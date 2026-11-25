// D89 trace marks: the saved-map frame dots every 11th recorded fix of the
// selected aircraft's trace and puts a callsign chip on the live end. These
// pin the pure helpers the Cesium overlay reads, so a future edit cannot
// silently shift the stride or the chip fallback chain.
import { describe, expect, it } from "vitest";
import * as Cesium from "cesium";
import {
  TRACE_DOT_STEP,
  traceChipText,
  traceDotIndices,
  trailEnd,
} from "./selectionTrack.js";

describe("traceDotIndices", () => {
  it("dots every 11th recorded fix starting at index 0", () => {
    expect(TRACE_DOT_STEP).toBe(11);
    expect(traceDotIndices(0)).toEqual([]);
    expect(traceDotIndices(1)).toEqual([0]);
    expect(traceDotIndices(11)).toEqual([0]);
    expect(traceDotIndices(12)).toEqual([0, 11]);
    expect(traceDotIndices(149)).toEqual(
      [0, 11, 22, 33, 44, 55, 66, 77, 88, 99, 110, 121, 132, 143],
    );
  });
});

describe("traceChipText", () => {
  it("prefers callsign, then registration, then ICAO24, then fallback", () => {
    expect(
      traceChipText({ callsign: "UAE751", registration: "A6-AAA", icao24: "8960f1", fallback: "8960F1" }),
    ).toBe("UAE751");
    expect(
      traceChipText({ callsign: "  ", registration: "A6-AAA", icao24: "8960f1", fallback: "8960F1" }),
    ).toBe("A6-AAA");
    expect(
      traceChipText({ callsign: null, registration: null, icao24: "8960f1", fallback: "8960F1" }),
    ).toBe("8960f1");
    expect(
      traceChipText({ callsign: "", registration: "", icao24: "", fallback: "8960F1" }),
    ).toBe("8960F1");
  });
});

describe("trailEnd", () => {
  const a = Cesium.Cartesian3.fromDegrees(8, 49, 11_000);
  const b = Cesium.Cartesian3.fromDegrees(8.1, 49.1, 11_000);

  it("writes the live end into Cesium's scratch instead of returning it untouched", () => {
    // The scratch arrives holding some other entity's position.
    const scratch = Cesium.Cartesian3.fromDegrees(4, 47, 0);
    const out = trailEnd([a, b], scratch);
    expect(out).toBe(scratch);
    expect(Cesium.Cartesian3.equals(out!, b)).toBe(true);
  });

  it("returns a copy of the end without a scratch, and nothing for an empty trail", () => {
    const out = trailEnd([a, b]);
    expect(out).not.toBe(b);
    expect(Cesium.Cartesian3.equals(out!, b)).toBe(true);
    expect(trailEnd([])).toBeUndefined();
  });
});

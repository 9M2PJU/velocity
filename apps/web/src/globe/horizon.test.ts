import { describe, expect, it } from "vitest";
import * as Cesium from "cesium";
import { behindHorizon } from "./horizon.js";

// The README world view: camera 24,000 km over 15 E, 20 N.
const camera = Cesium.Cartesian3.fromDegrees(15, 20, 24_000_000);
const at = (lon: number, lat: number, h = 0): Cesium.Cartesian3 =>
  Cesium.Cartesian3.fromDegrees(lon, lat, h);

describe("behindHorizon", () => {
  it("keeps a point on the near side", () => {
    expect(behindHorizon(camera, at(15, 20))).toBe(false); // under the camera
    expect(behindHorizon(camera, at(4.5, 52))).toBe(false); // Amsterdam
  });

  it("hides points on the far side, the ones that drew through the globe", () => {
    expect(behindHorizon(camera, at(-122.3, 47.6))).toBe(true); // Seattle
    expect(behindHorizon(camera, at(-79.5, 9))).toBe(true); // Panama Canal
  });

  it("judges a point in orbit by the same test", () => {
    // A GPS satellite over the far side is behind the Earth; over the near
    // side it is in plain view.
    expect(behindHorizon(camera, at(-165, -20, 20_200_000))).toBe(true);
    expect(behindHorizon(camera, at(15, 20, 20_200_000))).toBe(false);
  });
});

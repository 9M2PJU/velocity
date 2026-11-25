import * as Cesium from "cesium";

// A marker drawn with `disableDepthTestDistance: Infinity` is never buried by
// terrain, and for the same reason it is never hidden by the globe either: the
// situation pin for Seattle and a "Panama Canal" label drew straight through
// the Earth on a world view centred on Africa. Their `show` is this test.

const scaledCam = new Cesium.Cartesian3();
const scaledPt = new Cesium.Cartesian3();
const v = new Cesium.Cartesian3();

/** True when the ellipsoid stands between `camera` and `point` (both world
 *  coordinates). Cesium's EllipsoidalOccluder test, inlined as in
 *  GlobeToolbar: the class is not in the public typings. A point above the
 *  surface (a satellite) is judged by the same test. */
export function behindHorizon(
  camera: Cesium.Cartesian3,
  point: Cesium.Cartesian3,
  ellipsoid: Cesium.Ellipsoid = Cesium.Ellipsoid.WGS84,
): boolean {
  const cam = ellipsoid.transformPositionToScaledSpace(camera, scaledCam);
  const target = ellipsoid.transformPositionToScaledSpace(point, scaledPt);
  const vhSq = Cesium.Cartesian3.magnitudeSquared(cam) - 1;
  Cesium.Cartesian3.subtract(target, cam, v);
  const vtDotVc = -Cesium.Cartesian3.dot(v, cam);
  return vhSq < 0
    ? vtDotVc > 0
    : vtDotVc > vhSq &&
        (vtDotVc * vtDotVc) / Cesium.Cartesian3.magnitudeSquared(v) > vhSq;
}

/** A `show` property for a depth-test-free marker at `position`: false while
 *  the globe hides it from the camera. Re-evaluated every frame, and the
 *  answer only changes when the camera moves, which already renders. */
export function shownOverHorizon(
  viewer: Cesium.Viewer,
  position: Cesium.Cartesian3,
): Cesium.CallbackProperty {
  return new Cesium.CallbackProperty(
    () =>
      viewer.isDestroyed() ||
      !behindHorizon(viewer.camera.positionWC, position),
    false,
  );
}

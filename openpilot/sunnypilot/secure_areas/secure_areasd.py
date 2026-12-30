#!/usr/bin/env python3
import json
import math
import time

from openpilot.cereal import messaging
from openpilot.common.gps import get_gps_location_service
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.secure_areas import AREAS_FILE, allow_video, show_in_area, stop_video
from openpilot.sunnypilot.secure_areas.areas import EARTH_M_PER_DEG, Areas

HZ = 4.
PAUSE_M = 15.  # GPS is a few metres off
RESUME_M = 25.
RESUME_S = 3.
REACTION_S = 2.5  # until encoderd has stopped
LOOK_AHEAD_S = 3.
MIN_SPEED = 1.  # m/s, below that GPS doesn't know the direction
MAX_GPS_AGE_S = 2.
USUAL_INACCURACY_M, MAX_INACCURACY_M = 10., 150.
LAST_POSITION_M = 1000.  # the position is saved once a minute, the car can have driven on
UNKNOWN_SPEED = 70.  # m/s, without carState


class VideoGate:
  """No video in an area and right at its border, or when the car is about to enter one"""
  def __init__(self, clearance: float = 0.):
    self.clearance = clearance  # m the car is at least away from an area. 0 = unknown
    self.allowed = False
    self.in_area = False  # no video because of an area, not because the position is unknown
    self._clear_s = 0.

  def update(self, dt: float, measured: tuple[float, bool] | None, v_ego: float) -> bool:
    """measured: the distance to the nearest area and whether the car is about to enter one, None without a position"""
    if measured is not None:
      self.clearance, entering = measured
    else:  # for example in a tunnel: it can have driven straight to the nearest area
      self.clearance = max(0., self.clearance - abs(v_ego) * dt)
      entering = self.clearance <= abs(v_ego) * REACTION_S
    if self.allowed:
      self.allowed = self.clearance > PAUSE_M and not entering
      self._clear_s = 0.
    else:
      self._clear_s = self._clear_s + dt if self.clearance > RESUME_M and not entering else 0.
      self.allowed = self._clear_s >= RESUME_S
    if measured is not None:
      self.in_area = self.clearance <= RESUME_M or entering
    self.in_area &= not self.allowed
    return self.allowed


def last_clearance(areas: Areas, params: Params) -> float:
  """From where the last drive ended, until GPS knows better. Wrong if the car was moved without this device"""
  try:
    position = json.loads(params.get("LastGPSPositionFused") or "{}")
    clearance = areas.clearance(float(position["latitude"]), float(position["longitude"]))
  except (KeyError, TypeError, ValueError):
    return 0.
  return max(0., clearance - LAST_POSITION_M) if math.isfinite(clearance) else 0.


def measure(areas: Areas, gps, v_ego: float) -> tuple[float, bool] | None:
  accuracy, bearing = gps.horizontalAccuracy, math.radians(gps.bearingDeg)
  if not gps.hasFix or not 0. < accuracy <= MAX_INACCURACY_M or not all(map(math.isfinite, (gps.latitude, gps.longitude, bearing))):
    return None
  clearance = areas.clearance(gps.latitude, gps.longitude)
  entering = False
  if v_ego > MIN_SPEED and clearance < v_ego * LOOK_AHEAD_S + 1.:
    steps = math.ceil(v_ego * LOOK_AHEAD_S / 5.)
    for i in range(1, steps + 1):
      m = v_ego * LOOK_AHEAD_S * i / steps / EARTH_M_PER_DEG
      ahead = gps.latitude + m * math.cos(bearing), gps.longitude + m * math.sin(bearing) / math.cos(math.radians(gps.latitude))
      entering = entering or areas.clearance(*ahead) <= 0.
  return max(0., clearance - max(0., accuracy - USUAL_INACCURACY_M)), entering


def main() -> None:
  areas = Areas.load(AREAS_FILE)
  cloudlog.info(f"secure areas: {len(areas.starts)} areas")
  params = Params()
  gps_service = get_gps_location_service(params)
  sm = messaging.SubMaster([gps_service, "carState"])
  gate, last = VideoGate(last_clearance(areas, params)), time.monotonic()
  while True:
    time.sleep(1 / HZ)
    sm.update(0)
    now = time.monotonic()
    fresh = sm.seen[gps_service] and now - sm.logMonoTime[gps_service] / 1e9 < MAX_GPS_AGE_S
    v_ego = sm["carState"].vEgo if sm.alive["carState"] else UNKNOWN_SPEED
    before = gate.allowed
    if gate.update(now - last, measure(areas, sm[gps_service], v_ego) if fresh else None, v_ego):
      allow_video()
    else:
      stop_video()
      if gate.in_area:
        show_in_area()
    if gate.allowed != before:
      cloudlog.event("secure areas: video", allowed=gate.allowed)
    last = now


if __name__ == "__main__":
  main()

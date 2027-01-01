#!/usr/bin/env python3
import json
import math
import time
from pathlib import Path

from openpilot.cereal import messaging
from openpilot.common.gps import get_gps_location_service
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.secure_areas import AREAS_FILE, LAST_CLEARANCE_FILE, allow_video, show_in_area, stop_video
from openpilot.sunnypilot.secure_areas.areas import EARTH_M_PER_DEG, Areas

HZ = 4.
PAUSE_M = 15.  # GPS is a few meters off
RESUME_M = 25.
RESUME_S = 3.
REACTION_S = 2.5  # until encoderd has stopped
LOOK_AHEAD_S = 3.
MIN_SPEED = 1.  # m/s, below that GPS doesn't know the direction
MAX_GPS_AGE_S = 2.
USUAL_INACCURACY_M, MAX_INACCURACY_M = 10., 150.
SAVE_STEP_M = 100.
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


class LastClearance:
  """From where the last drive ended, until GPS knows better. Wrong if the car was moved without this device"""
  def __init__(self, params: Params, path: Path = LAST_CLEARANCE_FILE):
    self._params, self._path = params, path
    self._saved = math.inf

  def _position(self) -> str:
    return str(self._params.get("LastGPSPositionFused") or "")

  def load(self, areas: Areas) -> float:
    try:
      position = json.loads(self._position())
      clearance = areas.clearance(float(position["latitude"]), float(position["longitude"])) - LAST_POSITION_M
    except (KeyError, TypeError, ValueError):
      return 0.
    try:
      last = json.loads(self._path.read_text())
      if last["position"] == self._position():  # it drove on without GPS
        clearance = min(clearance, float(last["clearance"]))
    except FileNotFoundError:
      pass
    except (OSError, KeyError, TypeError, ValueError):
      return 0.
    return max(0., clearance) if math.isfinite(clearance) else 0.

  def save(self, clearance: float) -> None:
    """While the position is unknown"""
    if self._saved - clearance < SAVE_STEP_M and not (clearance <= 0. < self._saved):
      return
    try:
      tmp = self._path.with_suffix(".tmp")
      tmp.write_text(json.dumps({"position": self._position(), "clearance": max(0., clearance - SAVE_STEP_M)}))
      tmp.replace(self._path)
      self._saved = clearance
    except OSError:
      cloudlog.exception("secure areas: can't save the clearance")

  def known(self) -> None:
    self._saved = math.inf


def measure(areas: Areas, gps, v_ego: float, driven: float = 0.) -> tuple[float, bool] | None:
  """driven: m since this position"""
  # as in gps_fuser: some receivers report no horizontal accuracy
  accuracy = gps.horizontalAccuracy if gps.horizontalAccuracy > 0. else math.sqrt(3) * gps.verticalAccuracy
  bearing = math.radians(gps.bearingDeg)
  if not gps.hasFix or not 0. < accuracy <= MAX_INACCURACY_M or not all(map(math.isfinite, (gps.latitude, gps.longitude, bearing))):
    return None
  clearance = areas.clearance(gps.latitude, gps.longitude)
  entering = False
  look_ahead = driven + v_ego * LOOK_AHEAD_S
  if v_ego > MIN_SPEED and clearance < look_ahead + 1.:
    steps = math.ceil(look_ahead / 5.)
    for i in range(1, steps + 1):
      m = look_ahead * i / steps / EARTH_M_PER_DEG
      ahead = gps.latitude + m * math.cos(bearing), gps.longitude + m * math.sin(bearing) / math.cos(math.radians(gps.latitude))
      entering = entering or areas.clearance(*ahead) <= 0.
  return max(0., clearance - driven - max(0., accuracy - USUAL_INACCURACY_M)), entering


def main() -> None:
  try:
    areas = Areas.load(AREAS_FILE)
  except Exception:
    cloudlog.exception("secure areas: no area file, no video")
    while True:  # the shield says that there's no video
      stop_video()
      show_in_area()
      time.sleep(1.)
  cloudlog.info(f"secure areas: {len(areas.starts)} areas")
  params = Params()
  gps_service = get_gps_location_service(params)
  sm = messaging.SubMaster([gps_service, "carState"])
  last_clearance = LastClearance(params)
  gate, last = VideoGate(last_clearance.load(areas)), time.monotonic()
  gps_time, driven = 0, 0.
  while True:
    time.sleep(1 / HZ)
    sm.update(0)
    now = time.monotonic()
    fresh = sm.seen[gps_service] and now - sm.logMonoTime[gps_service] / 1e9 < MAX_GPS_AGE_S
    v_ego = sm["carState"].vEgo if sm.alive["carState"] else UNKNOWN_SPEED
    driven = driven + abs(v_ego) * (now - last) if sm.logMonoTime[gps_service] == gps_time else 0.
    gps_time = sm.logMonoTime[gps_service]
    before = gate.allowed
    measured = measure(areas, sm[gps_service], v_ego, driven) if fresh else None
    allowed = gate.update(now - last, measured, v_ego)
    if measured is None:
      last_clearance.save(gate.clearance)
    else:
      last_clearance.known()
    if allowed:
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

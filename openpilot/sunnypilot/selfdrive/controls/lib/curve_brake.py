"""Brakes as firmly as needed for a curve that Smart Cruise Control sees coming

Its map part starts to slow down for braking with 1.2 m/s^2, but the cruise law stops at 0.5 m/s^2, so the car would arrive too
fast. Only from above MIN_SPEED: slower than that 0.5 m/s^2 is enough, the targets there are often too low.
"""
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.map_controller import TARGET_OFFSET, TO_RADIANS, distance_to_point

GENTLE, MAX_DECEL = 0.5, 1.5  # m/s^2
MIN_SPEED = 50 * CV.KPH_TO_MS  # to start, it goes on below it
SLOWEST = 30 * CV.KPH_TO_MS  # below it the car slows down gently
END = 1 * CV.KPH_TO_MS  # over the target
VISION_OVER = (5 * CV.KPH_TO_MS, 25 * CV.KPH_TO_MS)  # the camera's curve has no distance: from GENTLE to MAX_DECEL
LOST_S = 0.5


class CurveBrake:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.active = False
    self._lost_s = 0.

  def update(self, vision, map_, v_ego: float) -> float:
    """The two parts of Smart Cruise Control. Returns the lowest acceleration in m/s^2, 0 for no change"""
    decel, over = 0., False
    if map_.is_active and (map_.target_lat, map_.target_lon) != (0., 0.):
      target = max(map_.output_v_target, SLOWEST)
      if v_ego > target + END:
        over = True
        here = map_.last_position
        distance = distance_to_point(here.latitude * TO_RADIANS, here.longitude * TO_RADIANS, map_.target_lat * TO_RADIANS, map_.target_lon * TO_RADIANS)
        decel = (v_ego ** 2 - target ** 2) / (2 * max(distance - target * TARGET_OFFSET, 1.))
    if vision.is_active:
      target = max(vision.v_target, SLOWEST)
      if v_ego > target + END:
        over = True
        low, high = VISION_OVER
        decel = max(decel, GENTLE + (MAX_DECEL - GENTLE) * (v_ego - target - low) / (high - low))

    self._lost_s = 0. if over else self._lost_s + self.dt
    if self._lost_s > LOST_S:
      self.active = False
    elif over and v_ego > MIN_SPEED:
      self.active = True
    return -min(decel, MAX_DECEL) if self.active and decel > GENTLE else 0.

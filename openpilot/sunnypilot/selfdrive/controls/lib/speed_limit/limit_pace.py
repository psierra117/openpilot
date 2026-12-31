"""How does the car's speed fit a speed limit that was taken? The color of its sign's glow.

reached: 95 to 103 % of it, at least MARGIN around it. speedingUp: slower and speeding up to it. heldBack: slower, because of a
car ahead, a curve or the driving model. slowing: faster. tooFast: the driver should brake, with one sound. Only on the way
down to a new limit: before its sign when the car can't get there in time, behind it when it's still TOO_FAST over.
All with the real speed: speedometers show a few percent more.
"""
from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import LATE_MARGIN_M

Pace = custom.LongitudinalPlanSP.SpeedLimit.Pace

SLOW, REACHED = 0.95, 1.03
MARGIN = 2. * CV.KPH_TO_MS
BACK = 1. * CV.KPH_TO_MS  # this far inside until it's reached again, so that the color doesn't flicker
TOO_FAST, TOO_FAST_END = 1.10, 1.08
HARD_DECEL, HARD_DECEL_END = 1.5, 1.3  # m/s^2
SOUND_DELAY_S = 0.3
GAP_S = 0.3  # Speed Limit Assist lets go for a moment when the set speed changes
SPEEDING_UP, HELD_BACK = 0.2, 0.05  # m/s^2, smoothed over ACCEL_S
ACCEL_S = 1.


class LimitPace:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self._reset()

  def _reset(self) -> None:
    self.pace = Pace.none
    self._target = self._gap_s = self._too_fast_s = 0.
    self._sounded = False
    self._new = True  # until it was reached once
    self._accel = 2 * SPEEDING_UP  # until it's clear that something holds the car back

  def update(self, v_ego: float, target: float, distance: float, driver_acts: bool, accel: float = 0., early: bool = False) -> bool:
    """target: the speed to drive at the limit, 0 = none was taken. distance: to its sign, 0 = passed. accel: what the car should do.
    early: taken before it counts, the car waits with speeding up. Returns True for the sound"""
    if target <= 0.:
      self._gap_s += self.dt
      if self._gap_s > GAP_S:
        self._reset()
      return False
    if abs(target - self._target) > 0.1:
      self._reset()
      self._target = target
    self._gap_s = 0.

    self._accel = 2 * SPEEDING_UP if early else self._accel + self.dt / ACCEL_S * (accel - self._accel)
    self.pace = self._get_pace(v_ego, target, distance)
    if self.pace == Pace.reached:
      self._new = False
    self._too_fast_s = self._too_fast_s + self.dt if self.pace == Pace.tooFast and not driver_acts else 0.
    if self._sounded or self._too_fast_s < SOUND_DELAY_S:
      return False
    self._sounded = True
    return True

  def _get_pace(self, v_ego: float, target: float, distance: float):
    low, high = min(SLOW * target, target - MARGIN), max(REACHED * target, target + MARGIN)
    if v_ego > high - (BACK if self.pace in (Pace.slowing, Pace.tooFast) else 0.):
      return Pace.tooFast if self._new and self._too_fast(v_ego, target, distance, self.pace == Pace.tooFast) else Pace.slowing
    if v_ego < low + (BACK if self.pace in (Pace.speedingUp, Pace.heldBack) else 0.):
      return Pace.speedingUp if self._accel > (SPEEDING_UP if self.pace == Pace.heldBack else HELD_BACK) else Pace.heldBack
    return Pace.reached

  @staticmethod
  def _too_fast(v_ego: float, target: float, distance: float, was: bool) -> bool:
    if v_ego <= (TOO_FAST_END if was else TOO_FAST) * target:
      return False
    if distance <= 0.:
      return True
    needed = (v_ego ** 2 - (REACHED * target) ** 2) / (2. * (distance + LATE_MARGIN_M))
    return needed > (HARD_DECEL_END if was else HARD_DECEL)

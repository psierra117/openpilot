"""Is the car slowing down fast enough for a speed limit that was taken? The color of its sign's glow.

reached: at most REACHED over it, and it stays that way until the next limit. slowing: still too fast. tooFast: the driver
should brake, with one sound. Before the sign that's when the car can't get there in time, behind it when it's still
TOO_FAST over. All in parts of the limit, and with the real speed: speedometers show a few percent more.
"""
from openpilot.cereal import custom
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import LATE_MARGIN_M

Pace = custom.LongitudinalPlanSP.SpeedLimit.Pace

REACHED = 1.03
TOO_FAST, TOO_FAST_END = 1.10, 1.08
HARD_DECEL, HARD_DECEL_END = 1.5, 1.3  # m/s^2
SOUND_DELAY_S = 0.3
GAP_S = 0.3  # Speed Limit Assist lets go for a moment when the set speed changes


class LimitPace:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self._reset()

  def _reset(self) -> None:
    self.pace = Pace.none
    self._target = self._gap_s = self._too_fast_s = 0.
    self._sounded = False

  def update(self, v_ego: float, target: float, distance: float, driver_acts: bool) -> bool:
    """target: the speed to drive at the limit, 0 = none was taken. distance: to its sign, 0 = passed. Returns True for the sound"""
    if target <= 0.:
      self._gap_s += self.dt
      if self._gap_s > GAP_S:
        self._reset()
      return False
    if abs(target - self._target) > 0.1:
      self._reset()
      self._target = target
    self._gap_s = 0.

    if self.pace != Pace.reached:
      was_too_fast = self.pace == Pace.tooFast
      self.pace = Pace.reached if v_ego <= REACHED * target else Pace.tooFast if self._too_fast(v_ego, target, distance, was_too_fast) else Pace.slowing
    self._too_fast_s = self._too_fast_s + self.dt if self.pace == Pace.tooFast and not driver_acts else 0.
    if self._sounded or self._too_fast_s < SOUND_DELAY_S:
      return False
    self._sounded = True
    return True

  @staticmethod
  def _too_fast(v_ego: float, target: float, distance: float, was: bool) -> bool:
    if v_ego <= (TOO_FAST_END if was else TOO_FAST) * target:
      return False
    if distance <= 0.:
      return True
    needed = (v_ego ** 2 - (REACHED * target) ** 2) / (2. * (distance + LATE_MARGIN_M))
    return needed > (HARD_DECEL_END if was else HARD_DECEL)

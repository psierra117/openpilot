"""Speed up to a raised set speed, with the MQB stock ACC buttons.

The driving model doesn't know the set speed. After a higher speed limit or +/RESUME it mostly goes on at about the old speed,
and the lowest acceleration wins. Here its mild holding back is lifted, up to a steady acceleration that depends on the driving
personality. Not while it has a reason: a car ahead, a curve, a planned stop, real slowing down, or the turn signal. Then the
model decides at once. After a curve or a car ahead it goes on, after BLOCKED_S of another reason it's over. The set speed,
a lower one, the brake pedal and turning cruise off end it too. After the gas pedal it goes on, or starts, if the car is still
below the set speed.
"""
import numpy as np

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import RAISE_ACCEL, Personality, personality_index

LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource
SCC_SOURCES = (LongitudinalPlanSource.sccVision, LongitudinalPlanSource.sccMap)

JERK = {Personality.relaxed: 0.6, Personality.standard: 0.6, Personality.aggressive: 1.0}  # m/s^3
START, END = 0.8, 0.3  # m/s below the set speed
MIN_SPEED = 5.5  # m/s, pulling away is left to the model
BLOCKED_S = 5.
LEAD_KEEP_S = 3.  # since a car ahead was last seen
SCC_S = 0.3  # Smart Cruise Control is the source for this long: a curve. Shorter it flickers, and its speed counts anyway
LATERAL_ACCEL = 2.0  # m/s^2, a tight curve or a roundabout, also when nothing slows the car for it
CURVE_KEEP_S = 1.  # since the last sign of a curve
BLINKER_SPEED = 60 * CV.KPH_TO_MS  # below it, it can be a turn to either side. Above it, to the right it can be an exit
# the model has a reason to hold back below the first value, and until it's above the second one again
MODEL_ACCEL = (-0.35, -0.25)  # m/s^2
MODEL_SLOWING = (-1.5, -1.0)  # m/s, the lowest speed it plans for the next PLAN_S compared to now, smoothed: it jumps a lot
MODEL_SLOWING_NOW = -3.0  # m/s, not smoothed
PLAN_S = 6.
SMOOTH_S = 0.5
STOP_V = 0.3  # m/s


class SpeedUp:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.active = False
    self._engaged = False
    self._raised = False  # since cruise was turned on or the set speed raised, also while on the gas pedal
    self._set_speed = 0.
    self._blocked_s = self._lifted_s = 0.
    self._since_lead = LEAD_KEEP_S
    self._scc_s = 0.
    self._since_curve = CURVE_KEEP_S
    self._slowing = 0.
    self._objects = False

  def _end(self, why: str) -> None:
    if self.active:
      cloudlog.event("speed_up", why=why, lifted_s=round(self._lifted_s, 1))
    self.active = False

  def update(self, sm, engaged: bool, pedal: bool, brake: bool, v_ego: float, set_speed: float) -> None:
    """Every planner cycle. pedal: the driver controls the speed. set_speed in m/s"""
    radar = sm['radarState']
    self._since_lead = 0. if radar.leadOne.present or radar.leadTwo.present else self._since_lead + self.dt
    raised = engaged and (set_speed > self._set_speed + 0.1 or not self._engaged)
    lowered = set_speed < self._set_speed - 0.1
    self._engaged, self._set_speed = engaged, set_speed
    self._raised = engaged and not lowered and not brake and (raised or sm['carState'].gasPressed or self._raised)

    if not engaged or pedal or brake:
      self._end("driver")
    elif lowered:
      self._end("lowered")
    elif set_speed - v_ego < END:
      self._end("reached")
    elif self._blocked_s > BLOCKED_S:
      self._end("blocked")

    if self._raised and not pedal:
      self._raised = False
      if set_speed - v_ego > START and not self.active:
        self.active, self._lifted_s = True, 0.
    if not self.active or raised:
      self._blocked_s = 0.

  def lift(self, sm, a_model: float, a_cruise: float, a_prev: float, curve_offset: float, source) -> float:
    """The model's acceleration, or a higher one towards the set speed"""
    self._scc_s = self._scc_s + self.dt if source in SCC_SOURCES else 0.
    tight = sm['carState'].vEgo ** 2 * abs(sm['controlsState'].curvature) > LATERAL_ACCEL
    self._since_curve = 0. if self._scc_s >= SCC_S or tight else self._since_curve + self.dt
    waiting = self._since_lead < LEAD_KEEP_S or self._since_curve < CURVE_KEEP_S or curve_offset != 0.
    objects = self._model_objects(sm, a_model) or self._other_reason(sm)
    if not self.active:
      return a_model
    self._blocked_s = self._blocked_s + self.dt if objects and not waiting else 0.
    if objects or waiting:
      return a_model
    personality = personality_index(sm['selfdriveState'].personality)
    a = min(RAISE_ACCEL[personality], a_cruise)
    if a <= a_model:
      return a_model
    self._lifted_s += self.dt
    return float(min(a, max(a_model, a_prev + JERK[personality] * self.dt)))  # comes gradually, goes at once

  def _other_reason(self, sm) -> bool:
    CS = sm['carState']
    turning = CS.rightBlinker or (CS.leftBlinker and CS.vEgo < BLINKER_SPEED)
    return bool(turning or CS.vEgo < MIN_SPEED)

  def _model_objects(self, sm, a_model: float) -> bool:
    """Every cycle, because of the smoothing. NaN counts as a reason"""
    model = sm['modelV2']
    v = np.asarray(model.velocity.x)
    if v.size != len(ModelConstants.T_IDXS) or not v.min() >= STOP_V or model.action.shouldStop:
      self._objects = True
      return True
    slowing = float(v[np.asarray(ModelConstants.T_IDXS) <= PLAN_S].min()) - sm['carState'].vEgo
    self._slowing += self.dt / SMOOTH_S * (max(slowing, 2 * MODEL_SLOWING_NOW) - self._slowing)
    i = 1 if self._objects else 0
    self._objects = a_model < MODEL_ACCEL[i] or self._slowing < MODEL_SLOWING[i] or slowing < MODEL_SLOWING_NOW
    return self._objects

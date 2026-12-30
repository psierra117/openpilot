"""Speed up to a raised set speed, with the MQB stock ACC buttons.

The driving model doesn't know the set speed. After a higher speed limit or +/RESUME it mostly goes on at about the old speed,
and the lowest acceleration wins. Here its mild holding back is lifted, up to an acceleration that depends on the driving
personality. Not while it has a reason: a car ahead, a curve, a planned stop, real slowing down, or the turn signal. Then the
model decides, and after BLOCKED_S of that it's over. The set speed, a lower one, the pedals and turning cruise off end it too.
"""
import numpy as np

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import RAISE_ACCEL, personality_index

LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource
SCC_SOURCES = (LongitudinalPlanSource.sccVision, LongitudinalPlanSource.sccMap)

JERK = 0.6  # m/s^3
START, END = 0.8, 0.3  # m/s below the set speed
MIN_SPEED = 5.5  # m/s, pulling away is left to the model
BLOCKED_S = 5.
LEAD_KEEP_S = 2.  # since a car ahead was last seen
BLINKER_SPEED = 60 * CV.KPH_TO_MS  # below it, it can be a turn to either side. Above it, to the right it can be an exit
# the model's holding back: lifted completely above the second value, not at all below the first
MODEL_ACCEL = (-0.35, -0.15)  # m/s^2
MODEL_SLOWING = (-1.5, -0.7)  # m/s, the lowest speed it plans for the next PLAN_S compared to now
PLAN_S = 6.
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

  def _end(self, why: str) -> None:
    if self.active:
      cloudlog.event("speed_up", why=why, lifted_s=round(self._lifted_s, 1))
    self.active = False

  def update(self, sm, engaged: bool, pedal: bool, v_ego: float, set_speed: float) -> None:
    """Every planner cycle. pedal: the driver is on one. set_speed in m/s"""
    radar = sm['radarState']
    self._since_lead = 0. if radar.leadOne.present or radar.leadTwo.present else self._since_lead + self.dt
    raised = engaged and (set_speed > self._set_speed + 0.1 or not self._engaged)
    lowered = set_speed < self._set_speed - 0.1
    self._engaged, self._set_speed = engaged, set_speed
    self._raised = engaged and not lowered and (raised or self._raised)

    if not engaged or pedal:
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
    if not self.active:
      return a_model
    weight = self._weight(sm, a_model, curve_offset, source)
    self._blocked_s = self._blocked_s + self.dt if weight <= 0. else 0.
    if weight <= 0.:
      return a_model
    cap = RAISE_ACCEL[personality_index(sm['selfdriveState'].personality)]
    a = min(cap, a_cruise)
    if a <= a_model:
      return a_model
    self._lifted_s += self.dt
    a = a_model + weight * (a - a_model)
    return float(min(a, max(a_model, a_prev + JERK * self.dt)))  # comes gradually, goes at once

  def _weight(self, sm, a_model: float, curve_offset: float, source) -> float:
    CS, model = sm['carState'], sm['modelV2']
    v = np.asarray(model.velocity.x)
    turning = CS.rightBlinker or (CS.leftBlinker and CS.vEgo < BLINKER_SPEED)
    if self._since_lead < LEAD_KEEP_S or curve_offset != 0. or source in SCC_SOURCES or turning or CS.vEgo < MIN_SPEED or \
       v.size != len(ModelConstants.T_IDXS) or v.min() < STOP_V or model.action.shouldStop:
      return 0.
    slowing = float(v[np.asarray(ModelConstants.T_IDXS) <= PLAN_S].min()) - CS.vEgo
    return float(np.interp(a_model, MODEL_ACCEL, (0., 1.)) * np.interp(slowing, MODEL_SLOWING, (0., 1.)))

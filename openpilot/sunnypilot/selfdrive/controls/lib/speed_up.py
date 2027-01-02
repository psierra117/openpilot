"""Speed-Up Helper (MqbSpeedUp): speed up to a raised set speed, with the MQB stock ACC buttons.

The driving model doesn't know the set speed. After a higher speed limit or +/RESUME it mostly goes on at about the old speed,
and the lowest acceleration wins. Here its mild holding back is lifted, up to a steady acceleration that depends on the driving
personality. Not while it has a reason: a car ahead, a curve, a planned stop, real slowing down, or the turn signal. Then the
model decides at once, and it goes on when the reason is gone. Except for a car that's still far ahead: then it closes the gap and
speeds up less and less, until the car is at the following distance and as fast as the one ahead (Lead). But not after a stop or
a turn, or when the model has slowed the car down a lot, for example for a village: then it's over until the driver asks for more.
The set speed, the brake pedal and turning cruise off end it too, a lower set speed only when the car is about there. After the
gas pedal it goes on, or starts, if the car is still below the set speed.

It doesn't speed up for nothing: shortly before the next lower limit, curve or junction it only holds the speed, see worth_it.py.

It also starts when the car falls a little behind the set speed for no reason, and then holds that speed. Not when a car ahead, a
curve or the model has slowed it down by more than SLOWED: the road may be a slower one now, so the driver has to ask. Except when
it was only a car ahead and the speed limit is known to be at least the set speed: then it goes on when the road is clear or the
car ahead gets away.
"""
from collections.abc import Iterable

import numpy as np

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot import PARAMS_UPDATE_PERIOD
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import RAISE_ACCEL, Personality, personality_index
from openpilot.sunnypilot.selfdrive.controls.lib.worth_it import Slow, worth_accel

LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource
PARAM = "MqbSpeedUp"
SCC_SOURCES = (LongitudinalPlanSource.sccVision, LongitudinalPlanSource.sccMap)

JERK = {Personality.relaxed: 0.6, Personality.standard: 0.6, Personality.aggressive: 1.0}  # m/s^3
START, END = 0.8, 0.3  # m/s below the set speed
FELL, FELL_S = 5 * CV.KPH_TO_MS, 1.  # this much below it, without a reason for this long: starts by itself
FELL_MAX = 25 * CV.KPH_TO_MS  # but not further below
MIN_SPEED = 5.5  # m/s, pulling away is left to the model
BLOCKED_S = 5.  # a planned stop, a turn or walking speed
SLOWED = 3.  # m/s, the model took off this much: it means it
SLOWED_KEEP_S = 1.  # still the same slowing down after a break this short
LEAD_KEEP_S = 3.  # since a car ahead was last seen
CLOSE_GAIN, CLOSING = 0.05, 2.  # 1/s and m/s: how much faster than the car ahead, for the distance and at most. Faster needs braking
CLOSE_S = 2.5  # until it has that speed
EASE_JERK = 0.5  # m/s^3, when a car shows up ahead
EASE_MIN = -1.  # m/s^2, firmer slowing down for it isn't eased: the model decides at once
ROOM_ACCEL = 0.2  # m/s^2, worth starting for
OTHER_S = 1.  # the model may see a car ahead a little earlier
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


class Lead:
  """How fast the car may speed up behind another one. For LEAD_KEEP_S it goes on without seeing it"""
  def __init__(self, dt: float):
    self.dt = dt
    self._cars: list[tuple[float, float]] = []  # distance and speed

  def update(self, radar, v_ego: float, follow_distance: float) -> float:
    cars = [(car.dRel, car.vLead) for car in (radar.leadOne, radar.leadTwo) if car.present]
    self._cars = cars or [(d + (v - v_ego) * self.dt, v) for d, v in self._cars]
    return min((self._accel(d, v, v_ego, follow_distance) for d, v in self._cars), default=0.)

  @staticmethod
  def _accel(distance: float, v_lead: float, v_ego: float, follow_distance: float) -> float:
    return (v_lead + min(CLOSE_GAIN * (distance - follow_distance), CLOSING) - v_ego) / CLOSE_S


class SpeedUp:
  def __init__(self, dt: float = DT_MDL, params: Params | None = None):
    self.dt = dt
    self._params = params  # without them it's always on
    self._setting = self._enabled = True
    self._frame = 0
    self.active = False
    self._engaged = False
    self._raised = False  # since cruise was turned on or the set speed raised, also while on the gas pedal
    self._set_speed = 0.
    self._blocked_s = self._lifted_s = 0.
    self._since_lead = LEAD_KEEP_S
    self._lead = Lead(dt)
    self._room_s = 0.  # only a car ahead, and it's far away
    self._scc_s = 0.
    self._since_curve = CURVE_KEEP_S
    self._slowing = 0.
    self._objects = False
    self._over = False  # until the driver asks for more
    self._holds = False  # it fell behind: goes on at the set speed
    self._free_s = 0.  # without a reason to hold back
    self._v_before, self._since_objects = 0., SLOWED_KEEP_S
    self._v_reason = 0.  # the highest speed since there was a reason to hold back
    self._lost = False  # it took off more than SLOWED: no start by itself
    self._had_lead = False  # since there was a reason to hold back
    self._other_s = 0.  # with a reason that isn't a car ahead or a curve

  def _end(self, why: str) -> None:
    if self.active:
      cloudlog.event("speed_up", why=why, lifted_s=round(self._lifted_s, 1))
    self.active = False

  def _read_params(self) -> None:
    if self._params is not None and self._frame % int(PARAMS_UPDATE_PERIOD / self.dt) == 0:
      self._setting = bool(self._params.get(PARAM, return_default=True))
    self._frame += 1

  def update(self, sm, engaged: bool, pedal: bool, brake: bool, v_ego: float, set_speed: float, always: bool = False,
             limit: float = 0.) -> None:
    """Every planner cycle. pedal: the driver controls the speed. set_speed in m/s. always: also with the setting off.
    limit: the speed limit here, 0 if it isn't known"""
    self._read_params()
    self._enabled = self._setting or always
    if not self._enabled:
      self._end("off")
    radar = sm['radarState']
    self._since_lead = 0. if radar.leadOne.present or radar.leadTwo.present else self._since_lead + self.dt
    raised = engaged and (set_speed > self._set_speed + 0.1 or not self._engaged)
    lowered = set_speed < self._set_speed - 0.1 and set_speed - v_ego < START
    self._engaged, self._set_speed = engaged, set_speed
    self._raised = engaged and not lowered and not brake and (raised or sm['carState'].gasPressed or self._raised)

    if not engaged or pedal or brake:
      self._end("driver")
    elif lowered:
      self._end("lowered")
      self._over = self._lost = False  # a new speed from the driver
    elif set_speed - v_ego < END and not self._holds:
      self._end("reached")
    elif self._over and not self._raised:
      self._end("blocked")
    elif self._holds and (self._lost or set_speed - v_ego > FELL_MAX):
      self._end("too slow")

    if self._raised and not pedal:
      self._raised = self._over = self._holds = self._lost = False
      self._blocked_s = self._v_before = self._v_reason = 0.
      if set_speed - v_ego > START and not self.active:
        self._start()
    elif not (self.active or self._over or self._lost or pedal or brake) and engaged and self._clear_s > FELL_S and FELL < set_speed - v_ego < FELL_MAX:
      self._start(holds=True)
    elif self._lost and self._only_lead and not (self.active or self._over or pedal or brake) and engaged and self._clear_s > FELL_S and limit > set_speed - 0.1:
      self._lost = False
      self._v_reason = 0.
      self._start()
    if not engaged:
      self._over = self._lost = False
      self._blocked_s = self._v_before = self._v_reason = 0.

  def _start(self, holds: bool = False) -> None:
    if not self._enabled:
      return
    self.active, self._holds, self._lifted_s = True, holds, 0.

  def lift(self, sm, a_model: float, a_cruise: float, a_prev: float, curve_offset: float, source,
           a_roll: float | None = None, junction: bool = False, slows_ahead: Iterable[Slow] = (),
           raise_accel: float | None = None, follow_distance: float = 0.) -> float:
    """The model's acceleration, or a higher one towards the set speed. a_roll: the car may roll freely, with this one.
    junction: the car slows down for one, that counts like the model slowing it down. slows_ahead: where it has to, later.
    raise_accel: instead of the personality's. follow_distance: m, 0 = it waits for every car ahead"""
    self._scc_s = self._scc_s + self.dt if source in SCC_SOURCES else 0.
    tight = sm['carState'].vEgo ** 2 * abs(sm['controlsState'].curvature) > LATERAL_ACCEL
    self._since_curve = 0. if self._scc_s >= SCC_S or tight else self._since_curve + self.dt
    curve = self._since_curve < CURVE_KEEP_S or curve_offset != 0.
    lead = self._since_lead < LEAD_KEEP_S
    waiting = lead or curve
    slows = self._model_objects(sm, a_model) or junction
    ends = self._stops(sm) or self._other_reason(sm)
    self._blocked_s = self._blocked_s + self.dt if ends and not waiting else 0.
    self._over |= self._blocked_s > BLOCKED_S or self._slowed_a_lot(sm['carState'].vEgo, slows, waiting)
    self._free_s = 0. if slows or ends or waiting else self._free_s + self.dt
    self._update_reason(slows, ends, junction)
    self._update_lost(sm['carState'].vEgo)
    a_lead = self._lead.update(sm['radarState'], sm['carState'].vEgo, follow_distance) if lead and follow_distance > 0. else 0.
    eases = lead and EASE_MIN < a_lead <= 0. and follow_distance > 0. and self.active and not self._over  # only from speeding up
    blocked = slows or ends or curve or (lead and a_lead <= 0. and not eases)
    self._room_s = self._room_s + self.dt if lead and not blocked and a_lead > ROOM_ACCEL else 0.
    if blocked:
      return a_model
    personality = personality_index(sm['selfdriveState'].personality)
    if self.active and not self._over:
      a = min(raise_accel or RAISE_ACCEL[personality], a_cruise)
      worth = worth_accel(sm['carState'].vEgo, self._set_speed, slows_ahead, personality, raise_accel)
      if worth is not None:
        a = min(a, worth)
      if lead:
        a = min(a, max(a_lead, a_prev - EASE_JERK * self.dt))
    elif a_roll is not None and self._free_s > FELL_S:
      a = min(a_roll, a_cruise)
    else:
      return a_model
    if a <= a_model:
      return a_model
    self._lifted_s += self.dt
    return float(min(a, max(a_model, a_prev + JERK[personality] * self.dt)))  # comes gradually, goes at once

  @property
  def _clear_s(self) -> float:
    return max(self._free_s, self._room_s)

  @property
  def _only_lead(self) -> bool:
    return self._had_lead and self._other_s < OTHER_S

  def _update_reason(self, slows: bool, ends: bool, junction: bool) -> None:
    """Before _update_lost"""
    if self._free_s > 0.:
      return
    if self._v_reason == 0. and not self._lost:  # a new one
      self._had_lead, self._other_s = False, 0.
    lead = self._since_lead < LEAD_KEEP_S
    self._had_lead |= lead
    if ends or junction:
      self._other_s = OTHER_S
    elif slows and not lead:
      self._other_s += self.dt

  def _update_lost(self, v_ego: float) -> None:
    """For any reason, but only below the set speed: slowing down to a lower one is what the driver wants"""
    v = min(v_ego, self._set_speed)
    if self._free_s == 0.:
      self._v_reason = max(min(self._v_reason, self._set_speed), v)
    self._lost |= v < min(self._v_reason, self._set_speed) - SLOWED
    if self._free_s > SLOWED_KEEP_S:
      self._v_reason = 0.
    if self._set_speed - v_ego < START:
      self._lost = False

  def _slowed_a_lot(self, v_ego: float, slows: bool, waiting: bool) -> bool:
    """The model itself slowed the car down, not for a curve or a car ahead"""
    self._since_objects = 0. if slows else self._since_objects + self.dt
    if waiting or self._since_objects > SLOWED_KEEP_S:
      self._v_before = 0.
    elif slows:
      self._v_before = max(self._v_before, v_ego)
    self._v_before = min(self._v_before, self._set_speed)  # not down to a lower set speed
    return v_ego < self._v_before - SLOWED

  @staticmethod
  def _stops(sm) -> bool:
    v = np.asarray(sm['modelV2'].velocity.x)
    return bool(sm['modelV2'].action.shouldStop or (v.size and v.min() < STOP_V))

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

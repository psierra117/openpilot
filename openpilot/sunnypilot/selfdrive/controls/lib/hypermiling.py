"""Hypermiling in E (MqbHypermiling), for MQB cars: drives for low consumption while the gear selector is in E

- Not faster than 100 km/h, except for the 3 % that eco_roll.py allows downhill. The set speed in the cluster stays.
- Uphill, from about 2 % on, the car gets slower instead of getting more gas, down to 80 km/h, or 5 % below a lower set speed
  or limit. It gets faster again on the next downhill, or with the engine if there's none within WAIT_S. The measured slope can
  be off by more than half a percent, for example with a loaded trunk, so it's compared with GPS while driving (SlopeBias).
- Downhill, from 80 km/h on, it only gets as fast as it rolls.
- Behind another car or a truck it keeps the following distance uphill as well, for the slipstream. That distance isn't changed,
  and trucks aren't told apart from cars.
- It rolls towards a lower speed limit, up to EARLY_M before the normal braking. Only if that limit counts without a question.
- It speeds up with pulse_accel(), also with the speed-up helper's own setting off: measured on an Octavia RS TDI, up to 80 km/h
  the engine is more efficient with a higher load, above that it makes no difference. Not more, so that the gearbox stays in a high gear.

It only ever lowers what cruise asks for. The one exception is above 100 km/h, where it lets the car roll instead of braking it.
The driving model, a car ahead, curves and junctions count as before.
"""
import math

import numpy as np

from opendbc.car.structs import car
from opendbc.sunnypilot.car.volkswagen.eco_coasting import HYPERMILING_MAX, roll_accel
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP
from openpilot.common.constants import CV
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import EARLY_DECEL, brake_distance

GearShifter = car.CarState.GearShifter

FLOOR, FLOOR_PART = 80 * CV.KPH_TO_MS, 0.95
PULSE_V, PULSE_ACCEL = (50 * CV.KPH_TO_MS, 80 * CV.KPH_TO_MS), (1.0, 0.8)  # m/s, m/s^2
JERK = 0.5  # m/s^3
PITCH_S = 1.  # smoothing
CLIMB = (0.02, 0.015)  # slope from which it's a hill, and until it's over
BIAS_S = (10., 90.)  # averaging, longer the longer it has learned
MAX_BIAS = 0.02
BIAS_SPEED = 12.  # m/s
MAX_SLOPE_ERROR = 0.05  # more is a bump or bad GPS
SAG_DECEL = -0.25  # m/s^2, the most on a steep hill
WAIT_S = 10.  # for a downhill, after a hill up or down
ROLLS = (0.05, 0.)  # m/s^2, the car gets faster by itself, and until it doesn't
FLOOR_GAIN = 0.4  # 1/s
OVER_DECEL = -0.15  # m/s^2, at least, above the highest speed
EARLY_M = 300.
ROLL_DECEL = (0.15, EARLY_DECEL)  # m/s^2
SLOW_MARGIN = 0.5  # m/s
FOLLOW = (1.3, 1.7)  # of the following distance
LEAD_KEEP_S = 3.


def pulse_accel(v_ego: float) -> float:
  return float(np.interp(v_ego, PULSE_V, PULSE_ACCEL))


class SlopeBias:
  """How much steeper the measured slope is than the road, compared with how fast GPS says the car climbs"""
  def __init__(self, dt: float):
    self.dt = dt
    self.bias = 0.
    self._learned_s = 0.

  def update(self, orientation, v_ego: float, gps_slope: float | None) -> None:
    if gps_slope is None or v_ego < BIAS_SPEED or len(orientation) != 3 or not math.isfinite(orientation[1]) or not math.isfinite(gps_slope):
      return
    error = math.sin(orientation[1]) - gps_slope
    if abs(error) < MAX_SLOPE_ERROR:
      self._learned_s += self.dt
      self.bias += self.dt / min(max(self._learned_s, BIAS_S[0]), BIAS_S[1]) * (error - self.bias)
      self.bias = min(max(self.bias, -MAX_BIAS), MAX_BIAS)


class Hypermiling:
  def __init__(self, CP, CP_SP, dt: float = DT_MDL):
    self.available = CP.brand == "volkswagen" and bool(CP_SP.flags & VolkswagenFlagsSP.HYPERMILING)
    self.dt = dt
    self.active = False
    self.slope_bias = SlopeBias(dt)
    self._reset()

  def _reset(self) -> None:
    self._pitch: float | None = None
    self._climbing = self._rolls = self.following = self.slowing = False
    self._wait_s = 0.
    self._since_lead = LEAD_KEEP_S

  def raise_accel(self, v_ego: float) -> float | None:
    """For the speed-up helper"""
    return pulse_accel(v_ego) if self.active else None

  def start(self, sm, engaged: bool, gps_slope: float | None = None) -> None:
    """Every planner cycle, before the others. gps_slope: climbing speed / speed, learned from in every gear"""
    if self.available and gps_slope is not None:
      self.slope_bias.update(sm['carControl'].orientationNED, sm['carState'].vEgo, gps_slope)
    self.active = self.available and engaged and sm['carState'].gearShifter == GearShifter.eco
    if not self.active:
      self._reset()

  def limit(self, speed: float) -> float:
    return min(speed, HYPERMILING_MAX) if self.active else speed

  def roll_set_speed(self, set_speed: float, v_cruise: float) -> float:
    """What the car may roll 3 % above. Not above a speed limit that is lower than the set speed"""
    return self.limit(set_speed) if v_cruise > HYPERMILING_MAX else set_speed

  def update(self, sm, v_ego: float, v_cruise: float, a_cruise: float, a_prev: float, follow_distance: float,
             slow_to: tuple[float, float] | None = None) -> float:
    """The acceleration for the set speed. v_cruise: without limit(). slow_to: the next lower speed limit and how far it is"""
    self.slowing = False
    if not self.active:
      return a_cruise
    self._update_following(sm['radarState'].leadOne, follow_distance)
    roll = self._update_slope(sm, v_ego)
    if roll is None:
      return a_cruise

    if HYPERMILING_MAX < v_ego <= v_cruise:  # not when it's too fast for the set speed or a limit as well
      return max(a_cruise, min(roll, OVER_DECEL))

    caps = []
    target = self.limit(v_cruise)
    if not self.following:
      caps.append(self._hill(v_ego, min(FLOOR, FLOOR_PART * target), roll))
    self.slowing = slow_to is not None and self._rolls_to(v_ego, *slow_to, roll)
    if self.slowing:
      caps.append(min(max(roll, -EARLY_DECEL), 0.))
    if not caps:
      return a_cruise
    return min(a_cruise, max(min(caps), a_prev - JERK * self.dt))  # comes gradually, never holds back firmer braking

  def _update_following(self, lead, follow_distance: float) -> None:
    self._since_lead = 0. if lead.present else self._since_lead + self.dt
    if lead.present:
      self.following = lead.dRel < follow_distance * FOLLOW[self.following]
    elif self._since_lead >= LEAD_KEEP_S:
      self.following = False

  def _update_slope(self, sm, v_ego: float) -> float | None:
    """Returns how the car would roll"""
    orientation = sm['carControl'].orientationNED
    if len(orientation) != 3 or not math.isfinite(orientation[1]):
      self._pitch, self._climbing, self._rolls, self._wait_s = None, False, False, 0.
      return None
    self._pitch = orientation[1] if self._pitch is None else self._pitch + self.dt / PITCH_S * (orientation[1] - self._pitch)
    roll = roll_accel(v_ego, self._pitch) + sm['carStateSP'].rollOffset
    # only for this: the offset for rolling is learned with the measured slope
    self._climbing = math.sin(self._pitch) - self.slope_bias.bias > CLIMB[self._climbing]
    self._rolls = roll > ROLLS[self._rolls]
    self._wait_s = WAIT_S if self._climbing or self._rolls else max(0., self._wait_s - self.dt)
    return roll

  def _hill(self, v_ego: float, floor: float, roll: float) -> float:
    if self._climbing and self._pitch is not None:
      a = max(SAG_DECEL, -9.81 * math.sin(self._pitch))
    elif self._rolls:
      a = roll
    elif self._wait_s > 0.:
      a = 0.
    else:
      a = pulse_accel(v_ego)
    return max(a, FLOOR_GAIN * (floor - v_ego))

  @staticmethod
  def _rolls_to(v_ego: float, v_target: float, distance: float, roll: float) -> bool:
    if v_ego < v_target + SLOW_MARGIN:
      return False
    decel = min(max(-roll, ROLL_DECEL[0]), ROLL_DECEL[1])
    start = (v_ego ** 2 - v_target ** 2) / (2. * decel)
    return distance < min(start, brake_distance(v_ego, v_target, EARLY_DECEL) + EARLY_M)

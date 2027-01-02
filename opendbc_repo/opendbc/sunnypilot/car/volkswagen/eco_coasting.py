"""Lets the gearbox coast in E with cruise on, on MQB cars

Without cruise the car opens the clutch in E when the driver lets go of the gas. With cruise the stock ACC and openpilot don't
allow it. Here it's allowed while the car, rolling freely on this slope, is at least about as fast as cruise wants it, and not
more than 3 % above the set speed, except when it rolls down to a new, lower one. The gearbox is asked to, but the car decides. It
doesn't when the engine says no, for example while the particle filter is regenerated.

How the car rolls also depends on the load, the tires and the wind. The difference to the measured car is learned on every drive
while the clutch is really open, with and without cruise.

COAST_PAUSE: the gearbox didn't open the clutch for a request while cruise was active, but 0.25 s after it was turned off. So
cruise reports "standby" while the car may coast, the same messages as while the driver is on the gas pedal. openpilot stays
engaged. Cruise is active again with the next message, 0.02 s, as soon as there's a car ahead or anything asks for more braking
than rolling does, but not before PAUSE_MIN_S. Not again for PAUSE_WAIT_S.
The car accepts cruise again only 0.54 to 0.56 s after it went to standby. A pause of a single message ended in a cruise fault:
the car was still in standby 0.5 s after "active" was sent again. Pauses from 0.72 s on were accepted at once.
"""
import math

from opendbc.car import ACCELERATION_DUE_TO_GRAVITY, structs
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP

GearShifter = structs.CarState.GearShifter

ROLL = (-0.11, -0.00038)  # m/s^2 and 1/m, on a level road with the clutch open, measured on an Octavia RS TDI
LEARN_S = 15.  # of rolling
SETTLE_S = 1.  # after the clutch opened
MAX_OFFSET = 0.25  # m/s^2
MAX_ERROR = 0.5  # m/s^2, more is a bump or a wrong slope
MAX_STEERING = 30.  # deg, a curve slows the car down as well
SURPLUS = (-0.08, 0.15)  # m/s^2, rolling compared to what cruise wants. Above it the car has to brake
SURPLUS_KEEP = (-0.18, 0.3)  # so that the clutch doesn't open and close all the time
MIN_ACCEL = -0.5  # m/s^2, firmer braking is never left to rolling
WAIT_S = 0.5
PAUSE_SURPLUS = 0.15  # m/s^2, cruise wants less than rolling by this much: it brakes
PAUSE_MIN_S = 0.7  # the car needs it, a shorter one can end in a cruise fault
PAUSE_WAIT_S = 2.  # so that it doesn't go on and off all the time, also since a car ahead was last seen
PITCH_S = 0.5  # smoothing
MIN_SPEED = 20 / 3.6  # m/s
MAX_OVER, BACK = 1.03, 1.005  # of the set speed
# A hill that made the car too fast would do it again and again. Cruise holds the speed there until rolling holds it as well
HOLDS_ACCEL = -0.02  # m/s^2, rolling surely doesn't make the car faster below it
HOLDS_S = 2.
SLOWER_ACCEL = -0.1  # m/s^2, rolling makes the car slower below it, for a new, lower set speed
HYPERMILING_MAX = 100 / 3.6  # m/s, the highest speed for "Hypermiling in E" (hypermiling.py)
FAR_BELOW = 0.97  # of the set speed, for example after it was raised: there's room to roll again


def roll_accel(v_ego: float, pitch: float) -> float:
  """pitch in rad, positive uphill"""
  return ROLL[0] + ROLL[1] * v_ego ** 2 - ACCELERATION_DUE_TO_GRAVITY * math.sin(pitch)


class RollEstimate:
  """Rolling on the current slope, None without a slope. And whether it has made the car too fast"""
  def __init__(self, dt: float):
    self.dt = dt
    self._pitch: float | None = None
    self.too_fast = False  # above 3 %, until the car is about back at the set speed. If it rolled there, the hill has to be over, too
    self.coming_down = False  # rolling makes it slower, and it hasn't been at the new set speed yet
    self._set_speed = 0.
    self._settled = False  # has been at the set speed since cruise was turned on or the set speed changed
    self._holds_s = 0.

  def update(self, orientation, engaged: bool, v_ego: float, set_speed: float, offset: float) -> float | None:
    if not engaged or abs(set_speed - self._set_speed) > 0.1:
      self.too_fast = self._settled = False
    self._set_speed = set_speed
    if len(orientation) != 3 or not math.isfinite(orientation[1]):
      self._pitch = None
      self._update_too_fast(None, v_ego, set_speed)
      return None
    pitch = orientation[1]
    self._pitch = pitch if self._pitch is None else self._pitch + self.dt / PITCH_S * (pitch - self._pitch)
    roll = roll_accel(v_ego, self._pitch) + offset
    self._update_too_fast(roll, v_ego, set_speed)
    return roll

  def _update_too_fast(self, roll: float | None, v_ego: float, set_speed: float) -> None:
    self._holds_s = self._holds_s + self.dt if roll is not None and roll < HOLDS_ACCEL else 0.
    if v_ego > set_speed * MAX_OVER:
      self.too_fast = True
    elif v_ego < set_speed * FAR_BELOW or (v_ego <= set_speed * BACK and (not self._settled or self._holds_s >= HOLDS_S)):
      self.too_fast = False
    self._settled |= v_ego <= set_speed * BACK
    self.coming_down = not self._settled and roll is not None and roll < SLOWER_ACCEL


class RollLearner:
  def __init__(self, dt: float):
    self.dt = dt
    self.offset = 0.
    self._rolling_s = 0.

  def update(self, CS, roll: float | None) -> None:
    """roll: the estimate, with the offset"""
    out = CS.out
    rolling = CS.rolls_freely and not out.gasPressed and not out.brakePressed and out.vEgo > MIN_SPEED and abs(out.steeringAngleDeg) < MAX_STEERING
    self._rolling_s = self._rolling_s + self.dt if rolling else 0.
    if roll is None or self._rolling_s < SETTLE_S:
      return
    error = out.aEgo - roll
    if abs(error) < MAX_ERROR:
      self.offset = min(max(self.offset + self.dt / LEARN_S * error, -MAX_OFFSET), MAX_OFFSET)


class EcoCoasting:
  def __init__(self, CP_SP, dt: float):
    self.CP_SP = CP_SP
    self.dt = dt
    self.active = False
    self.paused = False  # cruise, for the gearbox
    self._clear_s = 0.
    self._paused_s = 0.
    self._ready_s = 0.
    self._estimate = RollEstimate(dt)
    self.learner = RollLearner(dt)

  def update(self, CS, CC, controls_speed: bool, accel: float) -> bool:
    """Every ACC message. controls_speed: openpilot does, and it's not stopping or pulling away"""
    if not self.CP_SP.flags & VolkswagenFlagsSP.ECO_COASTING:
      return False
    set_speed = CC.hudControl.setSpeed
    if self.CP_SP.flags & VolkswagenFlagsSP.HYPERMILING:
      set_speed = min(set_speed, HYPERMILING_MAX)  # as the planner does
    roll = self._estimate.update(CC.orientationNED, controls_speed, CS.out.vEgo, set_speed, self.learner.offset)
    self.learner.update(CS, roll)
    CS.roll_offset = self.learner.offset  # for the planner
    low, high = SURPLUS_KEEP if self.active else SURPLUS
    ready = (controls_speed and CS.coasting_allowed and
             CS.out.gearShifter == GearShifter.eco and CS.out.vEgo > MIN_SPEED and (not self._estimate.too_fast or self._estimate.coming_down) and
             roll is not None and accel >= MIN_ACCEL and low <= roll - accel <= high)
    self._ready_s = self._ready_s + self.dt if ready else 0.
    self.active = bool(ready and (self.active or self._ready_s >= WAIT_S))
    if self.CP_SP.flags & VolkswagenFlagsSP.COAST_PAUSE:
      clear = ready and roll - accel <= PAUSE_SURPLUS and not CS.out.brakePressed and not CC.hudControl.leadVisible
      self._clear_s = self._clear_s + self.dt if clear else 0.
      may_pause = self.active and self._clear_s >= PAUSE_WAIT_S
      if self.paused:
        self._paused_s += self.dt
        self.paused = may_pause or self._paused_s < PAUSE_MIN_S - self.dt / 2
      else:
        # not when cruise already wants more speed than rolling gives, it would end again right away
        self._paused_s = 0.
        self.paused = may_pause and roll is not None and roll - accel >= SURPLUS[0]
    return self.active

"""Lets the car roll up to 3 % above the set speed in E, for "Hypermiling in E" on MQB cars

Cruise would brake a car that gets faster downhill right at the set speed, and brake it back to a slightly lower one. Here it
asks for what the car does by itself, so the gearbox can keep the clutch open (eco_coasting.py). Above 3 % it slows the car
down to the set speed as usual and holds it for the rest of the hill. Only for the set speed: a lower speed for a curve or a
speed limit counts at once, and so do the driving model and a car ahead.
"""
from opendbc.car.structs import car
from opendbc.sunnypilot.car.volkswagen.eco_coasting import FAR_BELOW, MIN_SPEED, SURPLUS, SURPLUS_KEEP, RollEstimate
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import RAISE_ACCEL, Personality

GearShifter = car.CarState.GearShifter

MAX_ACCEL = RAISE_ACCEL[Personality.relaxed]  # as fast as E speeds up with the engine
JERK = 0.6  # m/s^3


class EcoRoll:
  def __init__(self, CP, CP_SP, dt: float = DT_MDL):
    self.available = CP.brand == "volkswagen" and bool(CP_SP.flags & VolkswagenFlagsSP.ECO_COASTING)
    self.dt = dt
    self.a_roll: float | None = None  # the car may roll now, with this acceleration
    self._estimate = RollEstimate(dt)

  def update(self, sm, engaged: bool, v_ego: float, set_speed: float, v_cruise: float, a_cruise: float, a_prev: float) -> float:
    """The acceleration for the set speed. a_prev: the last one the car was asked for"""
    rolled, self.a_roll = self.a_roll is not None, None
    if not self.available:
      return a_cruise
    roll = self._estimate.update(sm['carControl'].orientationNED, engaged, v_ego, set_speed, sm['carStateSP'].rollOffset)
    if not engaged or roll is None or self._estimate.too_fast or not sm['carStateSP'].coastingAllowed or \
       sm['carState'].gearShifter != GearShifter.eco or v_ego < max(MIN_SPEED, set_speed * FAR_BELOW) or v_cruise < set_speed - 0.1:
      return a_cruise
    if roll - MAX_ACCEL > (SURPLUS_KEEP if rolled else SURPLUS)[1]:  # too steep, the clutch stays closed
      return a_cruise
    self.a_roll = min(roll, MAX_ACCEL, max(a_cruise, a_prev + JERK * self.dt))
    return max(a_cruise, self.a_roll)

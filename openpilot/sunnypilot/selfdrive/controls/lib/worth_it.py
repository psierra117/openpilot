"""For the Speed-Up Helper: how fast is it worth getting before the car has to slow down again?

Only as fast as the car can then hold for HOLD_S, until it has to brake for the next lower speed limit, curve or junction the map
knows. If nothing is worth it, the helper holds the speed. It never brakes, and it only limits the helper: the driving model and
the gas pedal may still speed up.
"""
from collections.abc import Iterable
from typing import NamedTuple

from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import COMFORT_DECEL, RAISE_ACCEL, Personality

HOLD_S = {Personality.relaxed: 20., Personality.standard: 15., Personality.aggressive: 10.}
CURVE_DECEL = 1.2  # m/s^2, what the map part of Smart Cruise Control plans with
APPROACH_S = 2.  # the last bit comes gently


class Slow(NamedTuple):
  speed: float  # m/s
  distance: float  # m
  decel: float  # m/s^2, how the car is going to brake for it


def limit_ahead(limit: float, distance: float, personality: int) -> Slow:
  return Slow(limit, distance, COMFORT_DECEL[personality])


def worth_speed(v_ego: float, slow: Slow, accel: float, hold_s: float) -> float:
  """Speeding up with accel to this speed, holding it for hold_s and braking to slow.speed takes just slow.distance"""
  k = 0.5 / accel + 0.5 / slow.decel
  c = slow.distance + 0.5 * v_ego ** 2 / accel + 0.5 * slow.speed ** 2 / slow.decel
  v = ((hold_s ** 2 + 4. * k * c) ** 0.5 - hold_s) / (2. * k)
  return max(v, slow.speed)


def worth_accel(v_ego: float, set_speed: float, slows: Iterable[Slow], personality: int, accel: float | None = None) -> float | None:
  """The most the helper may speed up, m/s^2, None without a limit. accel: instead of the personality's"""
  ahead = [s for s in slows if s.distance > 0. and s.speed < set_speed]
  if not ahead:
    return None
  v = min(worth_speed(v_ego, s, accel or RAISE_ACCEL[personality], HOLD_S[personality]) for s in ahead)
  return max(0., v - v_ego) / APPROACH_S if v < set_speed else None

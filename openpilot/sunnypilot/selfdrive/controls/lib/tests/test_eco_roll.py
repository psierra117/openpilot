import math
from itertools import pairwise
from types import SimpleNamespace as NS

import pytest

from opendbc.car.structs import car
from opendbc.sunnypilot.car.volkswagen.eco_coasting import roll_accel
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longitudinal_planner import get_cruise_accel
from openpilot.sunnypilot.selfdrive.controls.lib.eco_roll import EcoRoll

Gear = car.CarState.GearShifter
VW, ON = NS(brand="volkswagen"), NS(flags=1)


def drive(percents, seconds, kph=100., set_kph=100., v_cruise_kph=None, gear=Gear.eco, CP=VW, CP_SP=ON, engaged=True, orientation=True,
          allowed=True, a_model=None):
  roll, v, a_cruise, a_last, speeds, active = EcoRoll(CP, CP_SP), kph / 3.6, 0., 0., [], []
  if not callable(percents):
    percent = percents
    percents = lambda t: percent  # noqa: E731
  sm = {"carControl": NS(orientationNED=[]), "carState": NS(gearShifter=gear), "carStateSP": NS(rollOffset=0., coastingAllowed=allowed)}
  for i in range(round(seconds / DT_MDL)):
    if orientation:
      sm["carControl"].orientationNED = [0., math.atan(percents(i * DT_MDL) / 100), 0.]
    v_cruise = (v_cruise_kph or set_kph) / 3.6
    a = a_last if a_model is not None else a_cruise
    a_cruise = roll.update(sm, engaged, v, set_kph / 3.6, v_cruise, get_cruise_accel(v_cruise, v, a_cruise, a, DT_MDL), a)
    a_last = a_cruise if a_model is None else min(a_cruise, max(a_model, roll.a_roll if roll.a_roll is not None else a_model))
    v += a_last * DT_MDL
    speeds.append(v * 3.6)
    active.append(roll.a_roll is not None)
  return speeds, active


def test_once_per_hill():
  speeds, active = drive(-6., 60.)
  top = max(speeds)
  assert 102.9 < top < 104. and any(active)
  rest = speeds[speeds.index(top) + 200:]
  assert 99.9 < min(rest) and max(rest) < 100.6 and not any(active[-800:])  # no rolling and braking in turns


def test_the_next_hill_counts_again():
  _, active = drive(lambda t: 0. if 40. < t < 50. else -6., 65.)
  assert any(active[:300]) and not any(active[400:800]) and any(active[1000:])


@pytest.mark.parametrize("kph,percent", [(100, -12.), (100, -15.), (70, -11.)])
def test_too_steep_to_roll(kph, percent):
  speeds, active = drive(percent, 30., kph=kph, set_kph=kph)
  assert max(speeds) < kph + 0.1 and not any(active)


SLOPES = ((100, 400, 1100), (70, 260, 900), (50, 180, 800))  # km/h, from and to in 1/100 %


@pytest.mark.parametrize("kph,percent", [(kph, -p / 100) for kph, start, end in SLOPES for p in range(start, end, 15)])
def test_no_rolling_and_braking_in_turns(kph, percent):
  speeds, _ = drive(percent, 120., kph=kph, set_kph=kph)
  tops = [b for a, b, c in zip(speeds, speeds[1:], speeds[2:], strict=False) if a < b >= c and b > kph * 1.02]
  assert len(tops) <= 1


@pytest.mark.parametrize("kph,percent", [(100, -6.), (70, -5.)])
def test_into_a_hill_a_little_too_slow(kph, percent):
  speeds, _ = drive(percent, 40., kph=kph - 1, set_kph=kph, a_model=0.)
  assert max(speeds) > kph * 1.028


def test_not_from_far_below():
  _, active = drive(-6., 5., kph=60, a_model=0.)
  assert not any(active)


def test_a_little_too_fast_on_a_level_road_rolls_back():
  speeds, active = drive(0., 6., kph=102.5)
  assert active[15] and speeds[-1] < 101.
  assert min(b - a for a, b in pairwise(speeds)) / 3.6 / DT_MDL >= roll_accel(102.5 / 3.6, 0.) - 0.01


def test_level_road_holds_the_set_speed():
  speeds, _ = drive(0., 30.)
  assert 99.9 < min(speeds) and max(speeds) < 100.1


@pytest.mark.parametrize("no", [{"gear": Gear.drive}, {"CP": NS(brand="toyota")}, {"CP_SP": NS(flags=0)},
                                {"engaged": False}, {"orientation": False}, {"allowed": False},
                                {"v_cruise_kph": 80.}, {"kph": 110.}])
def test_never(no):
  _, active = drive(-4., 3., **no)
  assert not any(active)

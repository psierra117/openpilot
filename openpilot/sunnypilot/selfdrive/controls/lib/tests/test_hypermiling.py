import math
from types import SimpleNamespace as NS

import pytest

from opendbc.car.structs import car
from opendbc.sunnypilot.car.volkswagen.eco_coasting import roll_accel
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longitudinal_planner import get_cruise_accel
from openpilot.sunnypilot.selfdrive.controls.lib.eco_roll import EcoRoll
from openpilot.sunnypilot.selfdrive.controls.lib.hypermiling import (BEHIND_M, GO_ON_S, SAG_DECEL, Hypermiling, LimitAhead, SlowAhead, needed_decel,
                                                                          pulse_accel, tolerance)

Gear = car.CarState.GearShifter
VW, ON = NS(brand="volkswagen"), NS(flags=5)
NO_LEAD = NS(present=False, dRel=0.)


def drive(percent, seconds, kph=100., set_kph=100., v_cruise_kph=None, gear=Gear.eco, CP=VW, CP_SP=ON, engaged=True, lead=None, limit=None, orientation=True):
  """As the planner does it. percent: the slope, also as a function of the time. lead: its distance over time. limit: (km/h, m)"""
  eco, roll = Hypermiling(CP, CP_SP), EcoRoll(CP, CP_SP)
  v, a_cruise, x, speeds, accels = kph / 3.6, 0., 0., [], []
  slope = percent if callable(percent) else lambda t: percent
  sm = {"carControl": NS(orientationNED=[]), "carState": NS(gearShifter=gear), "carStateSP": NS(rollOffset=0., coastingAllowed=True), "radarState": NS()}
  for i in range(round(seconds / DT_MDL)):
    t = i * DT_MDL
    gap = lead(t) if lead else None
    sm["radarState"].leadOne = NO_LEAD if gap is None else NS(present=True, dRel=gap)
    sm["carControl"].orientationNED = [0., math.atan(slope(t) / 100), 0.] if orientation else []
    v_cruise = (v_cruise_kph or set_kph) / 3.6
    ahead = LimitAhead(limit[0] / 3.6, limit[1] - x, False) if limit else None
    if limit and x > limit[1]:
      v_cruise, ahead = limit[0] / 3.6, None
    eco.start(sm, engaged)
    target = eco.limit(v_cruise)
    a = eco.update(sm, v, v_cruise, get_cruise_accel(target, v, a_cruise, a_cruise, DT_MDL), a_cruise, 1.75 * v + 6., ahead)
    if eco.slow_speed > 0.:
      target = min(target, eco.slow_speed)
    a_cruise = roll.update(sm, engaged, v, eco.roll_set_speed(set_kph / 3.6, v_cruise), target, a, a_cruise)
    v = max(0., v + a_cruise * DT_MDL)
    x += v * DT_MDL
    speeds.append(v * 3.6)
    accels.append(a_cruise)
  return speeds, accels


@pytest.mark.parametrize("set_kph", [100, 130])
def test_level_road(set_kph):
  speeds, _ = drive(0., 60., set_kph=set_kph)
  assert 99.5 < min(speeds) and max(speeds) < 100.2


@pytest.mark.parametrize("percent", [2.5, 5., 10.])
@pytest.mark.parametrize("set_kph,floor", [(130, 80.), (100, 80.), (90, 80.), (70, 66.5), (50, 47.5)])
def test_gets_slower_uphill_but_not_too_slow(set_kph, floor, percent):
  speeds, accels = drive(percent, 90., kph=min(set_kph, 100), set_kph=set_kph)
  assert floor - 0.6 < min(speeds) < floor + 0.6 and abs(speeds[-1] - floor) < 0.6
  assert min(accels) >= SAG_DECEL - 0.01


def test_pulls_away_uphill():
  speeds, _ = drive(6., 60., kph=0.)
  assert 79. < speeds[-1] < 81.


def test_a_gentle_slope_is_no_hill():
  speeds, _ = drive(0.8, 60.)
  assert min(speeds) > 99.5


def learned(error, seconds=120., v=25., gps=0.01):
  eco = Hypermiling(VW, ON)
  sm = {"carControl": NS(orientationNED=[0., math.asin(0.01 + error), 0.]), "carState": NS(gearShifter=Gear.drive, vEgo=v)}
  for _ in range(round(seconds / DT_MDL)):
    eco.start(sm, True, gps)
  return eco.slope_bias.bias


def test_learns_how_wrong_the_slope_is():
  assert learned(0.0063) == pytest.approx(0.0063, abs=0.0005) and learned(-0.005) == pytest.approx(-0.005, abs=0.0005)
  assert abs(learned(0.0063, 2.)) < 0.002
  assert learned(0.03) == 0.02 and learned(0.08) == 0.
  assert learned(0.006, gps=None) == 0. and learned(0.006, v=8.) == 0. and learned(0.006, gps=math.nan) == 0.


def test_a_level_road_measured_too_steep_is_no_hill():
  eco = Hypermiling(VW, ON)
  sm = {"carControl": NS(orientationNED=[0., 0.022, 0.]), "carState": NS(gearShifter=Gear.eco, vEgo=25.), "carStateSP": NS(rollOffset=0.),
        "radarState": NS(leadOne=NO_LEAD)}
  results = []
  for _ in range(60 * 20):
    eco.start(sm, True, 0.012)
    results.append(eco.update(sm, 25., 27.7, 0.5, 0.5, 50.))
  assert results[100] < 0.5 and results[-1] == 0.5


def test_gets_faster_downhill_by_rolling():
  speeds, accels = drive(lambda t: 4. if t < 40. else -4., 120.)
  assert 79. < speeds[790] < 82.
  assert speeds[-1] > 90. and max(accels[820:60 * 20]) < 0.12
  assert max(speeds) < 103.9


def test_waits_for_a_downhill_then_speeds_up():
  speeds, _ = drive(lambda t: 4. if t < 40. else 0., 90.)
  assert speeds[40 * 20 + 160] < 82.  # 8 s later
  assert speeds[-1] > 99.


def test_speeds_up_normally_below():
  """Out of a village, slightly downhill"""
  speeds, _ = drive(-3., 30., kph=50.)
  assert speeds[15 * 20] > 78.


@pytest.mark.parametrize("gap,holds", [(45., True), (150., False)])
def test_slipstream(gap, holds):
  speeds, _ = drive(4., 30., kph=85., set_kph=100., v_cruise_kph=85., lead=lambda t: gap)
  assert (min(speeds) > 84.5) == holds


def test_a_lead_lost_for_a_moment_or_for_good():
  speeds, _ = drive(4., 60., kph=85., set_kph=85., lead=lambda t: None if 10. < t < 12. or t > 30. else 45.)
  assert min(speeds[:30 * 20]) > 84.5 and speeds[-1] < 82.


def test_above_100_it_rolls_down():
  speeds, accels = drive(0., 60., kph=120., set_kph=130.)
  assert min(accels) > -0.55 and min(accels[40:]) >= roll_accel(120 / 3.6, 0.) - 0.02 and 99. < speeds[-1] < 101.


@pytest.mark.parametrize("percent", [-3., -6., -10.])
def test_above_100_downhill_gets_back_to_100(percent):
  speeds, _ = drive(percent, 60., kph=115., set_kph=130.)
  assert speeds[-1] < 103.2


def test_minus_above_100_brakes():
  _, accels = drive(0., 4., kph=125., set_kph=105.)
  assert accels[-1] < -0.45


@pytest.mark.parametrize("percent", [0., -2., -5., 3.])
def test_rolls_towards_a_lower_limit(percent):
  on, _ = drive(percent, 60., limit=(70., 900.))
  off, _ = drive(percent, 60., limit=(70., 900.), CP_SP=NS(flags=1))
  assert min(on) > (66. if percent > 0. else 69.) and max(on[:400]) < 103.9
  if percent == 0.:
    i = next(i for i, v in enumerate(on) if v < 99.)
    x = sum(v / 3.6 * DT_MDL for v in on[:i])
    assert 200. < 900. - x < 900. and on[i + 100] < off[i + 100]


def test_not_faster_before_a_lower_limit():
  speeds, _ = drive(-6., 20., limit=(70., 400.))
  assert max(speeds) < 100.5


def test_no_rolling_above_a_speed_limit():
  speeds, _ = drive(-6., 40., set_kph=130., v_cruise_kph=90., kph=90.)
  assert max(speeds) < 90.2


@pytest.mark.parametrize("percent", [2., 1.7, 1.2, 0.5, 3.])
def test_no_hunting(percent):
  _, accels = drive(lambda t: percent + 0.4 * math.sin(t), 180.)
  turns = sum(1 for a, b in zip(accels[::20], accels[20::20], strict=False) if (a > 0.1) != (b > 0.1))
  assert turns <= 12


def test_firmer_braking_goes_first():
  eco = Hypermiling(VW, ON)
  sm = {"carControl": NS(orientationNED=[0., 0.05, 0.]), "carState": NS(gearShifter=Gear.eco), "carStateSP": NS(rollOffset=0.), "radarState": NS(leadOne=NO_LEAD)}
  eco.start(sm, True)
  for a in (-0.5, -1.5, -3.):
    assert eco.update(sm, 25., 20., a, 0., 50.) == a


def test_how_fast_it_speeds_up():
  assert [round(pulse_accel(kph / 3.6), 2) for kph in (0, 50, 65, 80, 100)] == [1., 1., 0.9, 0.8, 0.8]
  eco = Hypermiling(VW, ON)
  for gear, expected in ((Gear.eco, 1.), (Gear.drive, None)):
    eco.start({"carState": NS(gearShifter=gear)}, True)
    assert eco.raise_accel(10.) == expected


@pytest.mark.parametrize("no", [{"gear": Gear.drive}, {"gear": Gear.manumatic}, {"CP": NS(brand="toyota")}, {"CP_SP": NS(flags=1)}, {"engaged": False}])
@pytest.mark.parametrize("percent", [-3., 0., 5.])
def test_off(no, percent):
  no = {"CP_SP": ON, "CP": VW} | no
  assert drive(percent, 20., kph=110., set_kph=120., **no) == drive(percent, 20., kph=110., set_kph=120., **(no | {"CP_SP": NS(flags=no["CP_SP"].flags & 1)}))


def test_without_a_slope_only_the_highest_speed():
  speeds, _ = drive(5., 40., set_kph=130., orientation=False)
  assert 99. < min(speeds) and max(speeds) < 100.2


def to_limit(kph, limit_kph, known, counts_at, percent=0., seconds=60., on=True, curve_kph=None, real_percent=None):
  """The map knows the limit from known m before the sign on, Speed Limit Assist takes it counts_at m before it.
  Returns distance to the sign, speed and acceleration, and how long the car rolled"""
  eco = Hypermiling(VW, ON if on else NS(flags=1))
  v, a, x, limit = kph / 3.6, 0., -known, limit_kph / 3.6
  sm = {"carControl": NS(orientationNED=[0., math.atan(percent / 100), 0.]), "carState": NS(gearShifter=Gear.eco), "carStateSP": NS(rollOffset=0.),
        "radarState": NS(leadOne=NO_LEAD)}
  log, rolled = [], 0.
  for _ in range(round(seconds / DT_MDL)):
    counts = x >= -counts_at
    v_cruise = min(limit if counts else kph / 3.6, curve_kph / 3.6 if curve_kph else 99.)
    ahead = LimitAhead(limit, -x, counts) if x < 30. else None  # then the map has moved on
    eco.start(sm, True)
    a = eco.update(sm, v, v_cruise, get_cruise_accel(v_cruise, v, a, a, DT_MDL, -1.5 if counts else -0.5), a, 50., ahead)
    rolled += DT_MDL * (a < -0.05 and abs(a - roll_accel(v, math.atan(percent / 100))) < 0.03)
    v += a * DT_MDL
    x += v * DT_MDL
    log.append((x, v * 3.6, a))
  return log, rolled


def at(log, x):
  return next(v for d, v, _ in log if d >= x)


@pytest.mark.parametrize("kph,limit_kph,known,counts_at", [(100, 70, 757, 400), (100, 70, 490, 427), (100, 80, 770, 307), (80, 60, 766, 220), (100, 70, 1243, 400)])
def test_rolls_down_to_a_limit(kph, limit_kph, known, counts_at):
  log, rolled = to_limit(kph, limit_kph, known, counts_at)
  assert rolled > 10. and at(log, 0.) < limit_kph + tolerance(limit_kph / 3.6) * 3.6 + 0.5
  assert at(log, BEHIND_M + 15.) < limit_kph + 1. and min(a for _, _, a in log) > -0.8
  assert limit_kph - 1. < min(v for _, v, _ in log) and abs(log[-1][1] - limit_kph) < 0.5


@pytest.mark.parametrize("known,counts_at,percent", [(200, 200, 0.), (400, 400, -4.), (757, 400, -6.)])
def test_brakes_when_rolling_is_not_enough(known, counts_at, percent):
  log, _ = to_limit(100, 70, known, counts_at, percent)
  assert min(a for _, _, a in log) < -0.45
  assert at(log, 0.) < 75.6 and at(log, BEHIND_M + 15.) < 71.5


def test_a_limit_that_shows_up_late_is_braked_for_as_before():
  log, _ = to_limit(100, 50, 60, 60)
  assert min(a for _, _, a in log) < -1.4


def test_a_curve_goes_first():
  log, _ = to_limit(100, 70, 400, 400, curve_kph=60., seconds=20.)
  assert min(a for _, _, a in log[:100]) < -0.95  # the cruise law may use it all


def test_uphill_it_is_not_slower_than_the_limit():
  log, _ = to_limit(100, 70, 757, 350, 4.)
  assert min(v for _, v, _ in log) > 66.


def test_no_warning_while_it_rolls():
  from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.limit_pace import TOO_FAST
  for kph in range(30, 101, 10):
    assert kph + tolerance(kph / 3.6) * 3.6 + 0.9 < TOO_FAST * kph
  assert [round(tolerance(kph / 3.6) * 3.6, 1) for kph in (10, 30, 50, 60, 100)] == [0., 1.6, 4., 5., 5.]
  assert needed_decel(20., 25., 100.) == 0.


def test_rolls_before_a_junction():
  eco = Hypermiling(VW, ON)
  sm = {"carControl": NS(orientationNED=[0., 0., 0.]), "carState": NS(gearShifter=Gear.eco), "carStateSP": NS(rollOffset=0.), "radarState": NS(leadOne=NO_LEAD)}
  def accel(distance, speed=8.3, brakes_at=250., seconds=2.):
    a = 0.
    for _ in range(round(seconds / DT_MDL)):
      eco.start(sm, True)
      a = eco.update(sm, 27.7, 27.7, 0., a, 50., None, [SlowAhead(speed, distance, brakes_at)])
    return a
  assert accel(600.) == 0. and accel(380.) == pytest.approx(roll_accel(27.7, 0.), abs=0.01) and eco.slow_speed == 8.3
  assert accel(200.) == 0. and accel(380., speed=26.) == 0.  # the junction planner brakes, or it's not worth it
  eco.start(sm, False, go_on=True)  # the gas pedal: cruise doesn't control the speed meanwhile
  assert accel(380., seconds=GO_ON_S - 3.) == 0. and accel(380., seconds=5.) < -0.3


@pytest.mark.parametrize("percent", [0., -4.])
@pytest.mark.parametrize("vision,distance", [(True, 350.), (False, 350.), (False, 250.)])
def test_a_curve_before_the_sign(percent, vision, distance):
  """80 km/h in the curve, 70 behind it: no rolling into the curve. Cruise brakes with 0.5 m/s^2, 250 m isn't enough for that"""
  eco, v, a, x = Hypermiling(VW, ON), 100 / 3.6, 0., 0.
  sm = {"carControl": NS(orientationNED=[0., math.atan(percent / 100), 0.]), "carState": NS(gearShifter=Gear.eco), "carStateSP": NS(rollOffset=0.),
        "radarState": NS(leadOne=NO_LEAD)}
  while x < distance:
    eco.start(sm, True)
    slow = SlowAhead(80 / 3.6, 0., -math.inf) if vision else SlowAhead(80 / 3.6, distance - x, 150.)
    a = eco.update(sm, v, 70 / 3.6, get_cruise_accel(70 / 3.6, v, a, a, DT_MDL, -0.5), a, 50., LimitAhead(70 / 3.6, distance + 200. - x, True), [slow])
    v += a * DT_MDL
    x += v * DT_MDL
  assert v * 3.6 < (80.5 if distance > 300. else 83.)

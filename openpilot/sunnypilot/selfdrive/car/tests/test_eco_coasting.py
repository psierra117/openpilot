import math
from types import SimpleNamespace as NS

import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import structs
from opendbc.car.structs import car
from opendbc.car.volkswagen.carcontroller import CarController
from opendbc.car.volkswagen.carstate import CarState
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.mqbcan import create_acc_accel_control
from opendbc.car.volkswagen.values import CAR, VolkswagenFlags
from opendbc.sunnypilot.car.volkswagen.eco_coasting import PAUSE_MIN_S, EcoCoasting, roll_accel
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP
from openpilot.common.params import Params
from openpilot.sunnypilot.selfdrive.car.interfaces import _initialize_eco_coasting

Gear = structs.CarState.GearShifter
DT = 0.02


def slope(percent):
  return [0., math.atan(percent / 100), 0.]


def coast(accels, flags=VolkswagenFlagsSP.ECO_COASTING, gear=Gear.eco, v=20., allowed=True, active=True, percent=0., set_speed=20.):
  coasting = EcoCoasting(NS(flags=int(flags)), DT)
  CC = NS(orientationNED=slope(percent) if percent is not None else [], hudControl=NS(setSpeed=set_speed))
  return [coasting.update(NS(rolls_freely=False, coasting_allowed=allowed, out=NS(gearShifter=gear, vEgo=v)), CC, active, a) for a in accels]


def test_rolling_as_measured():
  assert [round(roll_accel(kph / 3.6, 0.), 2) for kph in (50, 70, 100)] == [-0.18, -0.25, -0.40]
  assert roll_accel(20., slope(-3.)[1]) == pytest.approx(0.03, abs=0.01) and roll_accel(20., slope(3.)[1]) < -0.5


def test_allowed_after_a_moment():
  result = coast([-0.25] * 50)
  assert not any(result[:24]) and all(result[26:])


@pytest.mark.parametrize("no", [{"flags": 0}, {"gear": Gear.drive}, {"gear": Gear.sport}, {"gear": Gear.manumatic}, {"v": 5.},
                                {"allowed": False}, {"active": False}, {"percent": None}, {"percent": 4.}, {"percent": -4.}])
def test_never(no):
  assert not any(coast([-0.25] * 100, **no))


@pytest.mark.parametrize("percent,accel,expected", [(0., 0., False), (-3., 0., True), (-5.5, 0., False), (-5.5, 0.2, True), (-4., 0.5, False),
                                                    (-8., 0.5, True), (2., -0.45, True), (6., -0.8, False)])
def test_the_slope_decides(percent, accel, expected):
  """Allowed when the hill makes the car as fast as the engine would, not when it has to brake"""
  assert coast([accel] * 100, percent=percent)[-1] == expected


def learn(true_offset, seconds, v=20., percent=-2., **kwargs):
  coasting = EcoCoasting(NS(flags=1), DT)
  accel = roll_accel(v, slope(percent)[1]) + true_offset
  out = NS(**({"gearShifter": Gear.eco, "vEgo": v, "aEgo": accel, "gasPressed": False, "brakePressed": False, "steeringAngleDeg": 0.} | kwargs))
  CS = NS(coasting_allowed=True, rolls_freely=kwargs.get("rolls_freely", True), out=out)
  for _ in range(round(seconds / DT)):
    coasting.update(CS, NS(orientationNED=slope(percent), hudControl=NS(setSpeed=v)), False, 0.)
  return CS.roll_offset


def test_learns_the_load():
  for offset in (-0.12, 0.1):
    assert learn(offset, 60.) == pytest.approx(offset, abs=0.01)
    assert abs(learn(offset, 3.)) < abs(offset) / 4  # not from a moment
  assert learn(0.9, 60.) == 0. and learn(0.4, 100.) == 0.25


@pytest.mark.parametrize("no", [{"rolls_freely": False}, {"gasPressed": True}, {"brakePressed": True}, {"steeringAngleDeg": 60.}, {"v": 4.}])
def test_doesnt_learn(no):
  assert learn(0.1, 30., **no) == 0.


def test_not_more_than_3_percent_too_fast():
  coasting = EcoCoasting(NS(flags=1), DT)
  def run(v):
    CC = NS(orientationNED=slope(-3.), hudControl=NS(setSpeed=100 / 3.6))
    accel = roll_accel(v / 3.6, slope(-3.)[1])
    return [coasting.update(NS(rolls_freely=False, coasting_allowed=True, out=NS(gearShifter=Gear.eco, vEgo=v / 3.6)), CC, True, accel) for _ in range(50)][-1]
  assert [run(v) for v in (99, 102.9, 103.1, 102, 100.8, 100.3)] == [True, True, False, False, False, True]


def test_cruise_turned_on_or_changed_on_a_hill():
  for engaged_before, old in ((False, 100), (True, 100), (True, 130)):
    coasting = EcoCoasting(NS(flags=1), DT)
    result = []
    for i in range(200):
      set_kph = 110 if i > 99 else old
      CC = NS(orientationNED=slope(-5.), hudControl=NS(setSpeed=set_kph / 3.6))
      CS = NS(rolls_freely=False, coasting_allowed=True, out=NS(gearShifter=Gear.eco, vEgo=110 / 3.6))
      result.append(coasting.update(CS, CC, engaged_before or i > 99, roll_accel(110 / 3.6, slope(-5.)[1])))
    assert result[-1]


def test_braking_and_speeding_up_end_it_at_once():
  for a in (-0.6, 0.2):
    result = coast([-0.25] * 50 + [a] + [-0.25] * 20)
    assert result[49] and not any(result[50:])


def test_it_doesnt_flicker():
  assert all(coast([-0.25] * 50 + [-0.4, -0.12, -0.3, -0.45] * 20)[50:])


def test_the_particle_filter():
  coasting, out = EcoCoasting(NS(flags=1), DT), NS(gearShifter=Gear.eco, vEgo=20.)
  CC = NS(orientationNED=slope(0.), hudControl=NS(setSpeed=20.))
  assert [coasting.update(NS(rolls_freely=False, coasting_allowed=True, out=out), CC, True, -0.25) for _ in range(50)][-1]
  assert not coasting.update(NS(rolls_freely=False, coasting_allowed=False, out=out), CC, True, -0.25)


@pytest.mark.parametrize("active,coasting,info", [(True, False, 2), (True, True, 0), (False, False, 0)])
def test_message(active, coasting, info):
  packer, parser = CANPacker("vw_mqb"), CANParser("vw_mqb", [("ACC_06", 0), ("ACC_07", 0)], 0)
  msgs = create_acc_accel_control(packer, 0, 1, active, -0.2, 3, False, False, False, coasting=coasting)
  parser.update([(1, msgs)])
  assert parser.vl["ACC_07"]["ACC_Freilauf_Info"] == info
  assert parser.vl["ACC_07"]["ACC_Freilauf_Anf"] == (active and coasting)
  assert parser.vl["ACC_06"]["ACC_Freilaufstrategie_TSK"] == 0
  if active:
    assert parser.vl["ACC_07"]["ACC_Sollbeschleunigung_02"] == pytest.approx(-0.2, abs=0.006)
    assert parser.vl["ACC_07"]["ACC_Folgebeschl"] == pytest.approx(3.02)  # the panda insists on it


@pytest.mark.parametrize("on,longitudinal,flags,expected", [(True, True, 0, True), (False, True, 0, False), (True, False, 0, False),
                                                            (True, True, VolkswagenFlags.PQ, False), (True, True, VolkswagenFlags.MEB, False)])
def test_setting(on, longitudinal, flags, expected):
  params = Params()
  params.put_bool("MqbHypermiling", on, block=True)
  CP_SP = structs.CarParamsSP()
  _initialize_eco_coasting(car.CarParams(brand="volkswagen", flags=int(flags), openpilotLongitudinalControl=longitudinal), CP_SP, params)
  assert bool(CP_SP.flags & VolkswagenFlagsSP.ECO_COASTING) == expected


def test_the_car_controller():
  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  CP.openpilotLongitudinalControl = True
  CP_SP = CarInterface.get_non_essential_params_sp(CP, CAR.SKODA_OCTAVIA_MK3)
  ci = CarInterface(CP, CP_SP)
  CP_SP.flags |= int(VolkswagenFlagsSP.ECO_COASTING)  # set after the car interface was made
  assert isinstance(ci.CS, CarState) and isinstance(ci.CC, CarController)
  ci.CS.out = car.CarState(vEgo=20., gearShifter=car.CarState.GearShifter.eco).as_reader()
  ci.CS.coasting_allowed = True
  ci.CS.gra_stock_values = {"COUNTER": 0}
  ci.CS.ldw_stock_values = {}
  parser = CANParser("vw_mqb", [("ACC_07", 0)], ci.CC.CAN.pt)
  CC = car.CarControl.new_message(enabled=True, longActive=True)
  CC.orientationNED = slope(0.)
  CC.hudControl.setSpeed = 20.
  CC.actuators.accel = -0.25
  CC.actuators.longControlState = "pid"
  seen = []
  for i in range(200):
    if i == 150:
      CC.actuators.accel = -0.6
    _, msgs = ci.apply(CC.as_reader(), structs.CarControlSP(), i * 10_000_000)
    parser.update([(i * 10_000_000 + 1, msgs)])
    seen.append(parser.vl["ACC_07"]["ACC_Freilauf_Info"])
  assert seen[40] == 2 and set(seen[60:150]) == {0} and set(seen[155:]) == {2}


def test_hypermiling_rolls_above_100_not_above_the_set_speed():
  flags = VolkswagenFlagsSP.ECO_COASTING | VolkswagenFlagsSP.HYPERMILING
  assert not any(coast([0.] * 100, flags=flags, v=104 / 3.6, percent=-4., set_speed=130 / 3.6))
  assert any(coast([0.] * 100, v=104 / 3.6, percent=-4., set_speed=130 / 3.6))


@pytest.mark.parametrize("on,flags", [(False, 0), (True, 5)])
def test_hypermiling_also_coasts(on, flags):
  params = Params()
  params.put_bool("MqbHypermiling", on, block=True)
  params.remove("MqbCoastPausesCruise")
  for long in (True, False):
    CP_SP = structs.CarParamsSP()
    _initialize_eco_coasting(car.CarParams(brand="volkswagen", openpilotLongitudinalControl=long), CP_SP, params)
    assert CP_SP.flags == (flags if long else 0)


PAUSE = VolkswagenFlagsSP.ECO_COASTING | VolkswagenFlagsSP.COAST_PAUSE


def pause(steps, flags=PAUSE):
  """steps: (seconds, accel, lead, brake pedal). Returns after which ones cruise is paused"""
  coasting, result = EcoCoasting(NS(flags=int(flags)), DT), []
  for seconds, accel, lead, brake in steps:
    for _ in range(round(seconds / DT)):
      coasting.update(NS(rolls_freely=False, coasting_allowed=True, out=NS(gearShifter=Gear.eco, vEgo=20., brakePressed=brake)),
                      NS(orientationNED=slope(0.), hudControl=NS(setSpeed=20., leadVisible=lead)), True, accel)
    result.append(coasting.paused)
  return result


def test_cruise_pauses_to_coast():
  assert pause([(1.9, -0.25, False, False), (0.3, -0.25, False, False)]) == [False, True]
  assert pause([(5., -0.25, False, False)], VolkswagenFlagsSP.ECO_COASTING) == [False]
  assert pause([(5., -0.25, False, False)], VolkswagenFlagsSP.COAST_PAUSE) == [False]


@pytest.mark.parametrize("accel,lead,brake", [(-0.25, True, False), (-0.45, False, False), (-2., False, False), (-0.25, False, True), (0.5, False, False)])
def test_cruise_is_back_with_the_next_message(accel, lead, brake):
  assert pause([(3., -0.25, False, False), (DT, accel, lead, brake), (1.9, -0.25, False, False), (0.7, -0.25, False, False)]) == [True, False, False, True]


@pytest.mark.parametrize("accel,lead,brake", [(-0.25, True, False), (-2., False, False), (-0.25, False, True), (0.5, False, False)])
def test_a_pause_is_never_too_short_for_the_car(accel, lead, brake):
  """A single message of standby ended in a cruise fault"""
  coasting, paused = EcoCoasting(NS(flags=int(PAUSE)), DT), []
  for _ in range(300):
    started = any(paused)
    coasting.update(NS(rolls_freely=False, coasting_allowed=True, out=NS(gearShifter=Gear.eco, vEgo=20., brakePressed=brake and started)),
                    NS(orientationNED=slope(0.), hudControl=NS(setSpeed=20., leadVisible=lead and started)), True, accel if started else -0.25)
    paused.append(coasting.paused)
  first = paused.index(True)
  assert sum(paused) == round(PAUSE_MIN_S / DT) and all(paused[first:first + sum(paused)])


def test_no_pause_when_cruise_wants_more_speed():
  """Coasting still goes on, but it's about to end"""
  assert pause([(1.5, -0.25, False, False), (3., -0.12, False, False)]) == [False, False]
  assert pause([(1.5, -0.25, False, False), (3., -0.12, False, False), (0.1, -0.25, False, False)])[-1]


@pytest.mark.parametrize("keys,flags", [((), 0), (("MqbCoastPausesCruise",), 0), (("MqbHypermiling", "MqbCoastPausesCruise"), 13)])
def test_pause_needs_hypermiling(keys, flags):
  params = Params()
  for key in ("MqbHypermiling", "MqbCoastPausesCruise"):
    params.put_bool(key, key in keys, block=True)
  CP_SP = structs.CarParamsSP()
  _initialize_eco_coasting(car.CarParams(brand="volkswagen", flags=0, openpilotLongitudinalControl=True), CP_SP, params)
  for key in ("MqbHypermiling", "MqbCoastPausesCruise"):
    params.remove(key)
  assert CP_SP.flags == flags


def test_the_messages_while_cruise_is_paused():
  """As with the driver on the gas pedal, and active again at once for a car ahead"""
  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  CP.openpilotLongitudinalControl = True
  CP_SP = CarInterface.get_non_essential_params_sp(CP, CAR.SKODA_OCTAVIA_MK3)
  ci = CarInterface(CP, CP_SP)
  CP_SP.flags |= int(PAUSE)
  assert isinstance(ci.CS, CarState) and isinstance(ci.CC, CarController)
  ci.CS.out = car.CarState(vEgo=20., gearShifter=Gear.eco, cruiseState=car.CarState.CruiseState(available=True)).as_reader()
  ci.CS.coasting_allowed = True
  ci.CS.gra_stock_values = {"COUNTER": 0}
  ci.CS.ldw_stock_values = {}
  parser = CANParser("vw_mqb", [("ACC_02", 0), ("ACC_06", 0), ("ACC_07", 0)], ci.CC.CAN.pt)
  CC = car.CarControl.new_message(enabled=True, longActive=True)
  CC.orientationNED = slope(0.)
  CC.hudControl.setSpeed = 20.
  CC.actuators.accel = -0.25
  CC.actuators.longControlState = "pid"
  seen = []
  for i in range(400):
    CC.hudControl.leadVisible = i >= 300
    _, msgs = ci.apply(CC.as_reader(), structs.CarControlSP(), i * 10_000_000)
    parser.update([(i * 10_000_000 + 1, msgs)])
    seen.append((parser.vl["ACC_06"]["ACC_Status_ACC"], round(parser.vl["ACC_06"]["ACC_Sollbeschleunigung_02"], 2), parser.vl["ACC_07"]["ACC_Freilauf_Info"],
                 parser.vl["ACC_02"]["ACC_Status_Anzeige"]))
  assert seen[190][0] == 3 and set(seen[220:300]) == {(2, 3.01, 0, 2)}
  assert {s[:2] for s in seen[302:]} == {(3, -0.25)} and seen[310][3] == 3


def test_rolls_down_to_a_lower_set_speed():
  """100 to 70 km/h: the clutch may stay open although the car is much too fast, but not downhill where it wouldn't get slower"""
  def run(percent):
    coasting, result = EcoCoasting(NS(flags=int(PAUSE | VolkswagenFlagsSP.HYPERMILING)), DT), []
    for i in range(500):
      kph = 100. if i < 200 else 90.
      CC = NS(orientationNED=slope(percent), hudControl=NS(setSpeed=(100. if i < 200 else 70.) / 3.6, leadVisible=False))
      CS = NS(rolls_freely=False, coasting_allowed=True, out=NS(gearShifter=Gear.eco, vEgo=kph / 3.6, brakePressed=False))
      result.append(coasting.update(CS, CC, True, roll_accel(kph / 3.6, slope(percent)[1])) and coasting.paused)
    return result
  assert all(run(0.)[150:]) and not any(run(-4.)[250:])

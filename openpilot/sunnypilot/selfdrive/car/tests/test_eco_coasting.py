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
from opendbc.sunnypilot.car.volkswagen.eco_coasting import EcoCoasting, roll_accel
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
  params.put_bool("MqbEcoCoasting", on, block=True)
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


@pytest.mark.parametrize("keys,flags", [((), 0), (("MqbEcoCoasting",), 1), (("MqbHypermiling",), 5), (("MqbEcoCoasting", "MqbHypermiling"), 5)])
def test_hypermiling_also_coasts(keys, flags):
  params = Params()
  for key in ("MqbEcoCoasting", "MqbHypermiling"):
    params.put_bool(key, key in keys, block=True)
  for long in (True, False):
    CP_SP = structs.CarParamsSP()
    _initialize_eco_coasting(car.CarParams(brand="volkswagen", openpilotLongitudinalControl=long), CP_SP, params)
    assert CP_SP.flags == (flags if long else 0)

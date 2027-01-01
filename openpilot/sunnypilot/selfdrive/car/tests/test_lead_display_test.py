from types import SimpleNamespace as NS

import pytest

from opendbc.can.parser import CANParser
from opendbc.car import structs
from opendbc.car.structs import car
from opendbc.car.volkswagen.carcontroller import CarController
from opendbc.car.volkswagen.carstate import CarState
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.values import CAR, VolkswagenFlags
from opendbc.sunnypilot.car.volkswagen.lead_display_test import PASS_STEPS, STEP_S, VALUES, LeadDisplayTest, get_step
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP
from openpilot.common.params import Params
from openpilot.sunnypilot.selfdrive.car.interfaces import _initialize_lead_display_test

Gear = car.CarState.GearShifter
NORMAL = (8, 50., 2)
ON = int(VolkswagenFlagsSP.LEAD_DISPLAY_TEST)


def test_two_passes_with_every_value():
  steps = [get_step(i * STEP_S + 0.1) for i in range(2 * PASS_STEPS)]
  numbers = [0, 0, *range(1, len(VALUES) + 1)]
  assert steps == [(n, False) for n in numbers] + [(n, True) for n in numbers]
  assert get_step(2 * PASS_STEPS * STEP_S + 0.1) == steps[0]
  assert min(VALUES) == 1 and max(VALUES) == 1021  # 0, 1022 and 1023 are special displays


@pytest.mark.parametrize("flags,standstill,gear,enabled", [(0, True, Gear.park, False), (ON, False, Gear.park, False), (ON, True, Gear.drive, False),
                                                           (ON, True, Gear.neutral, False), (ON, True, Gear.park, True)])
def test_only_while_parked_with_cruise_off(flags, standstill, gear, enabled):
  test = LeadDisplayTest(NS(flags=flags))
  CS = NS(out=NS(standstill=standstill, gearShifter=gear))
  assert all(test.update(CS, NS(enabled=enabled), t, *NORMAL) == NORMAL for t in range(130))


@pytest.mark.parametrize("on,longitudinal,flags,expected", [(True, True, 0, ON), (False, True, 0, 0), (True, False, 0, 0), (True, True, VolkswagenFlags.PQ, 0)])
def test_setting(on, longitudinal, flags, expected):
  params = Params()
  params.put_bool("MqbLeadDisplayTest", on, block=True)
  CP_SP = structs.CarParamsSP()
  _initialize_lead_display_test(car.CarParams(brand="volkswagen", flags=int(flags), openpilotLongitudinalControl=longitudinal), CP_SP, params)
  params.remove("MqbLeadDisplayTest")
  assert CP_SP.flags == expected


def drive(gear):
  """What the car controller sends in two passes: the cluster's values, and if anything asks the car to accelerate"""
  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  CP.openpilotLongitudinalControl = True
  CP_SP = CarInterface.get_non_essential_params_sp(CP, CAR.SKODA_OCTAVIA_MK3)
  ci = CarInterface(CP, CP_SP)
  CP_SP.flags |= ON
  assert isinstance(ci.CS, CarState) and isinstance(ci.CC, CarController)
  ci.CS.out = car.CarState(standstill=True, gearShifter=gear, cruiseState={"available": True}).as_reader()
  ci.CS.gra_stock_values = {"COUNTER": 0}
  ci.CS.ldw_stock_values = {}
  parser = CANParser("vw_mqb", [("ACC_02", 0), ("ACC_06", 0)], ci.CC.CAN.pt)
  CC = car.CarControl.new_message()
  CC.orientationNED = [0., 0., 0.]
  cluster, acc = [], set()
  for i in range(int(2 * PASS_STEPS * STEP_S * 100)):
    now = i * 10_000_000
    _, msgs = ci.apply(CC.as_reader(), structs.CarControlSP(), now)
    parser.update([(now + 1, msgs)])
    hud = parser.vl["ACC_02"]
    step = (hud["ACC_Abstandsindex"], round(hud["ACC_Wunschgeschw_02"]), hud["ACC_Status_Anzeige"])
    if i > 20 and (not cluster or cluster[-1] != step):
      cluster.append(step)
    acc.add(parser.vl["ACC_06"]["ACC_Status_ACC"])
  return cluster, acc


def test_what_the_car_gets():
  cluster, acc = drive(Gear.park)
  one_pass = [(0, 100), *((v, 100 + i) for i, v in enumerate(VALUES, 1))]
  assert cluster == [(*s, 2) for s in one_pass] + [(*s, 3) for s in one_pass]
  assert 3 not in acc  # cruise itself never gets active
  cluster, _ = drive(Gear.drive)
  assert {(s[0], s[2]) for s in cluster} == {(0, 2)}

from types import SimpleNamespace

import pytest

from opendbc.car import Bus
from opendbc.car.structs import car
from opendbc.car.volkswagen.carstate import CarState
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.values import CAR, CarControllerParams, VolkswagenFlags
from openpilot.cereal import custom, log
from openpilot.common.params import Params
from openpilot.selfdrive.controls.lib.longitudinal_mpc_lib.long_mpc import get_T_FOLLOW
from openpilot.sunnypilot.selfdrive.car.gear_personality import DISTANCE_S, PARAM, distance_index, get_personality, personality_from_gear_enabled, \
                                                                step_distance
from openpilot.sunnypilot.selfdrive.selfdrived.follow_distance_alert import distance_alert

Gear = car.CarState.GearShifter
B = car.CarState.ButtonEvent.Type
AGGRESSIVE, STANDARD, RELAXED = range(3)
E, D, S, M, SELECTOR_D, SELECTOR_M = 10, 8, 9, 14, 5, 14


def read_gears(*steps):
  """(gearbox, selector) as sent by the car"""
  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  CP.transmissionType = car.CarParams.TransmissionType.automatic
  cs = SimpleNamespace(CCP=CarControllerParams(CP), selector_gear=Gear.unknown, parse_gear_shifter=CarState.parse_gear_shifter)
  return [CarState.parse_mqb_gear(cs, *step) for step in steps]  # ty: ignore[invalid-argument-type]


def test_paddles_are_not_the_manual_gate():
  for program, gear in ((E, Gear.eco), (D, Gear.drive), (S, Gear.sport)):
    assert read_gears((program, SELECTOR_D), (M, SELECTOR_D), (program, SELECTOR_D)) == [gear] * 3
  assert read_gears((D, SELECTOR_D), (M, SELECTOR_M), (13, SELECTOR_M), (D, SELECTOR_D)) == [Gear.drive, Gear.manumatic, Gear.manumatic, Gear.drive]


def test_without_the_selector_the_manual_gate_is_never_reported():
  assert read_gears((M, 0), (S, 0), (M, 0)) == [Gear.drive, Gear.sport, Gear.sport]


def test_other_gears():
  assert read_gears((5, 8), (6, 7), (M, SELECTOR_D), (7, 6)) == [Gear.park, Gear.reverse, Gear.drive, Gear.neutral]


def test_the_selector_is_optional():
  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  parser = CarState.get_can_parsers(CP, None)[Bus.alt]
  assert parser.vl["Getriebe_06"]["GE_Ist_Fahrstufe"] == 0
  for i in range(300):
    parser.update([(i * 10_000_000, [])])
  assert parser.can_valid


@pytest.mark.parametrize("gear,personality", [(Gear.eco, RELAXED), (Gear.drive, STANDARD), (Gear.sport, AGGRESSIVE), (Gear.manumatic, None),
                                              (Gear.park, None), (Gear.reverse, None), (Gear.unknown, None)])
def test_personality(gear, personality):
  assert get_personality(car.CarState(gearShifter=gear)) == personality


def test_distance_buttons():
  def press(button, distance, separate, pressed=False):
    return step_distance(car.CarState(buttonEvents=[car.CarState.ButtonEvent(type=button, pressed=pressed)]), distance, separate)

  assert press(B.altButton2, STANDARD, True) == RELAXED and press(B.altButton2, RELAXED, True) == RELAXED
  assert press(B.gapAdjustCruise, STANDARD, True) == AGGRESSIVE
  assert [press(B.gapAdjustCruise, d, False) for d in (RELAXED, STANDARD, AGGRESSIVE)] == [STANDARD, AGGRESSIVE, RELAXED]
  assert press(B.gapAdjustCruise, STANDARD, False, pressed=True) is None and press(B.accelCruise, STANDARD, True) is None


def test_the_distance_counts_only_when_it_is_sent():
  def index(personality, distance):
    ss = log.SelfdriveState.new_message(personality=personality).as_reader()
    return distance_index({"selfdriveState": ss, "selfdriveStateSP": custom.SelfdriveStateSP.new_message(followDistance=distance)})

  assert [index(p, 0) for p in range(3)] == [0, 1, 2]
  assert [index(AGGRESSIVE, d + 1) for d in range(3)] == [0, 1, 2]


def test_the_alert_says_what_the_planner_does():
  for i, seconds in enumerate(DISTANCE_S):
    assert float(seconds) == get_T_FOLLOW(i)
    assert distance_alert(i).alert_text_1 == f"Following Distance: {seconds} s"


@pytest.mark.parametrize("flags,longitudinal,on,expected", [(0, True, True, True), (0, True, False, False), (0, False, True, False),
                                                            (VolkswagenFlags.MEB, True, True, False)])
def test_enabled(flags, longitudinal, on, expected):
  Params().put_bool(PARAM, on, block=True)
  CP = car.CarParams(brand="volkswagen", flags=int(flags), openpilotLongitudinalControl=longitudinal)
  assert personality_from_gear_enabled(CP, Params()) == expected

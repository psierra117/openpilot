from itertools import pairwise
from types import SimpleNamespace as NS

import pytest

from opendbc.can import CANParser
from opendbc.car import structs
from opendbc.car.structs import car
from opendbc.car.volkswagen.carcontroller import CarController
from opendbc.car.volkswagen.carstate import CarState
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.values import CAR
from opendbc.sunnypilot.car.volkswagen.lead_distance import LeadDistance

DT = 0.06
NONE = NS(status=False, dRel=0.)


def show(gap=None, v=100 / 3.6, d=None, display=None, seconds=DT, two=False):
  display = display or LeadDistance(DT)
  if gap is not None and d is None:
    d = 6. + gap * v
  lead = NONE if d is None else NS(status=True, dRel=d)
  for _ in range(round(seconds / DT)):
    position = display.update(NS(leadOne=NONE, leadTwo=lead) if two else NS(leadOne=lead, leadTwo=NONE), v)
  return position


@pytest.mark.parametrize("gap,position", [(0., 1), (0.5, 1), (0.9, 2), (1.25, 3), (1.45, 8), (1.75, 13), (2., 14), (2.2, 15), (5., 15)])
def test_the_lines_are_the_following_distances(gap, position):
  for kph in (50, 100, 130):
    assert show(gap, kph / 3.6) == position


def test_any_detected_car_is_shown():
  assert show() == 0
  assert show(d=150.) == 15 and show(d=80., two=True) == 15
  assert show(d=6., v=0.) == 1 and show(d=40., v=0.) == 15


def test_it_follows_calmly():
  display = LeadDistance(DT)
  assert show(2.5, display=display) == 15
  positions = [show(0.4, display=display) for _ in range(150)]
  assert positions[-1] == 1 and positions[0] == 15
  assert all(0 <= a - b <= 2 for a, b in pairwise(positions))
  display = LeadDistance(DT)
  show(1.45, display=display)
  assert {show(1.45 + 0.02 * (-1) ** i, display=display) for i in range(100)} == {8}


def test_a_short_gap_and_a_new_car():
  display = LeadDistance(DT)
  assert show(0.9, display=display) == 2
  assert show(display=display, seconds=0.4) == 2 and show(display=display, seconds=0.3) == 0
  assert show(3., display=display) == 15  # doesn't come from where the last one was


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_broken_values(bad):
  assert show(d=bad) == 0 and show(1.45, v=bad, d=30.) == 0


@pytest.mark.parametrize("digital,d,expected", [(False, 6. + 1.45 * 25., 8), (False, 20., 1), (True, 20., 512)])
@pytest.mark.parametrize("enabled", [True, False])
def test_the_car_controller(digital, d, expected, enabled):
  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  CP.openpilotLongitudinalControl = True
  ci = CarInterface(CP, CarInterface.get_non_essential_params_sp(CP, CAR.SKODA_OCTAVIA_MK3))
  assert isinstance(ci.CS, CarState) and isinstance(ci.CC, CarController)
  ci.CS.out = car.CarState(vEgo=25., cruiseState={"available": True}).as_reader()
  ci.CS.gra_stock_values, ci.CS.ldw_stock_values = {"COUNTER": 0}, {}
  ci.CS.upscale_lead_car_signal = digital
  parser = CANParser("vw_mqb", [("ACC_02", 0)], ci.CC.CAN.pt)
  CC = car.CarControl.new_message(enabled=enabled, longActive=enabled)
  CC.hudControl.leadVisible = True
  CC_SP = structs.CarControlSP()
  CC_SP.leadOne = structs.LeadData(status=True, dRel=d)
  for i in range(200):
    _, msgs = ci.apply(CC.as_reader(), CC_SP, i * 10_000_000)
    parser.update([(i * 10_000_000 + 1, msgs)])
    if i == 50:
      assert parser.vl["ACC_02"]["ACC_Abstandsindex"] == 0  # the kind of cluster isn't known yet
  assert parser.vl["ACC_02"]["ACC_Abstandsindex"] == expected
  assert parser.vl["ACC_02"]["ACC_Status_Anzeige"] == (3 if enabled else 2)

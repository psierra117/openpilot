import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car.volkswagen.mqbcan import create_acc_hud_control
from opendbc.sunnypilot.car.volkswagen.distance_display import DistanceDisplay

DT = 0.01


def seconds(display, s, engaged=True, available=True, distance=1):
  return sum(display.update(engaged, available, distance) for _ in range(round(s / DT))) * DT


def test_when_it_shows():
  display = DistanceDisplay(DT)
  assert seconds(display, 5, engaged=False) == 0
  assert seconds(display, 5) == pytest.approx(2, abs=0.05)  # cruise is on
  assert seconds(display, 5) == 0
  assert seconds(display, 5, distance=2) == pytest.approx(2, abs=0.05)
  assert seconds(display, 1, distance=3) == pytest.approx(1, abs=0.05)
  assert seconds(display, 5, distance=2) == pytest.approx(2, abs=0.05)
  assert seconds(display, 5, engaged=False, distance=2) == 0
  assert seconds(display, 5, engaged=False, available=False, distance=1) == 0


@pytest.mark.parametrize("distance, step", [(0, 1), (1, 1), (2, 3), (3, 5)])
@pytest.mark.parametrize("show", [True, False])
def test_the_message(distance, step, show):
  parser = CANParser("vw_mqb", [("ACC_02", 0)], 0)
  parser.update([(1, [create_acc_hud_control(CANPacker("vw_mqb"), 0, 3, 100., 8, distance, show_distance=show)])])
  acc = parser.vl["ACC_02"]
  assert acc["ACC_Gesetzte_Zeitluecke"] == step and acc["ACC_Anzeige_Zeitluecke"] == show and acc["ACC_Display_Prio"] == (1 if show else 3)
  assert acc["ACC_Status_Anzeige"] == 3 and acc["ACC_Abstandsindex"] == 8

"""RESUME takes the limit Speed Limit Assist is asking about, with the MQB stock ACC buttons"""
import pytest

from openpilot.cereal import custom
from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit import speed_limit_assist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP

B = car.CarState.ButtonEvent.Type
State = custom.LongitudinalPlanSP.SpeedLimit.AssistState


class Drive:
  def __init__(self, monkeypatch, vag=True, set_kph=60):
    self.now, self.toggle, self.set_kph = 100., 0, set_kph
    monkeypatch.setattr(speed_limit_assist.time, "monotonic", lambda: self.now)
    params = Params()
    params.put("SpeedLimitMode", int(Mode.assist), block=True)
    params.put_bool("IsMetric", True, block=True)
    params.put_bool("VagStalkBehavior", vag, block=True)
    self.sla = SpeedLimitAssist(car.CarParams(brand="volkswagen", openpilotLongitudinalControl=True, pcmCruise=False), custom.CarParamsSP())

  def release(self, button):
    self.toggle ^= 1 << button

  def run(self, seconds, limit, enabled=True):
    for _ in range(round(seconds / DT_MDL)):
      self.now += DT_MDL
      self.sla.update_buttons(self.toggle)
      ms = limit * CV.KPH_TO_MS
      self.sla.update(enabled, False, 15., 0., self.set_kph * CV.KPH_TO_MS, ms, ms, limit > 0, 0., EventsSP())
    return self.sla.state


@pytest.mark.parametrize("vag,button,limit,taken", [
  (True, B.resumeCruise, 50, True), (True, B.resumeCruise, 100, True), (True, B.accelCruise, 50, False), (True, B.setCruise, 100, False),
  (True, B.decelCruise, 50, False),
  (True, B.setCruise, 50, False), (True, B.accelCruise, 100, False), (False, B.resumeCruise, 50, False), (False, B.resumeCruise, 100, True),
  (False, B.decelCruise, 50, True), (False, B.accelCruise, 100, True)])
def test_answer(monkeypatch, vag, button, limit, taken):
  d = Drive(monkeypatch, vag)
  assert d.run(2., limit) == State.preActive
  d.release(button)
  assert d.run(0.2, limit) == (State.active if taken else State.preActive)


@pytest.mark.parametrize("vag,state", [(True, State.inactive), (False, State.preActive)])
def test_another_speed_declines(monkeypatch, vag, state):
  d = Drive(monkeypatch, vag, set_kph=100)
  assert d.run(2., 70) == State.preActive
  d.set_kph = 90
  assert d.run(0.1, 70) == state
  if vag:
    d.release(B.resumeCruise)
    assert d.run(8., 70) == State.inactive  # not asked again
    assert d.run(0.1, 80) == State.preActive  # the next one


@pytest.mark.parametrize("limit", [50, 100])
def test_turning_cruise_on_is_no_answer(monkeypatch, limit):
  d = Drive(monkeypatch)
  d.run(1., limit, enabled=False)
  for _ in range(3):  # also when it's pulled again before the question
    d.release(B.resumeCruise)
    d.run(0.15, limit)
  assert d.run(3., limit) == State.preActive


def test_pulled_before_the_limit_changed(monkeypatch):
  d = Drive(monkeypatch)
  d.run(10., 60)
  d.release(B.resumeCruise)
  d.run(0.1, 60)
  assert d.run(1., 50) == State.preActive


def test_six_seconds_to_answer(monkeypatch):
  d = Drive(monkeypatch)
  d.run(1., 60)
  assert d.run(5.8, 50) == State.preActive
  assert d.run(0.5, 50) == State.inactive
  d.release(B.resumeCruise)
  assert d.run(1., 50) == State.inactive

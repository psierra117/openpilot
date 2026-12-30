"""test_early_limit.py's drives, with limits read by the camera"""
import json

from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.tests.test_early_limit import MINUS, RES, Drive, Early, Pace, State
from openpilot.sunnypilot.tsr import SERVICE


class CameraDrive(Drive):
  sign_id = 0

  def __init__(self, monkeypatch, **kwargs):
    super().__init__(monkeypatch, tsr=2, **kwargs)

  def sign(self, limit):
    self.sign_id += 1
    self.sm[SERVICE] = json.dumps({"signs": [{"id": self.sign_id, "kind": "limit", "limit": limit, "agreement": 1., "second": False, "length": 0,
                                              "distance": 0, "left": False, "both_sides": True, "other_lane": False, "overhead": False}]}).encode()

  def step(self):
    if self.frame % 4 == 0:
      self.sm.logMonoTime[SERVICE], self.sm.seen[SERVICE] = self.frame + 1, True
    super().step()
    assert not self.planner.camera_limit.broken


def test_the_maps_next_limit_while_the_cameras_is_used(monkeypatch):
  d = CameraDrive(monkeypatch, kph=120, current=120, upcoming=70, sign=2500.)
  d.sign(100)
  d.run(2.)
  assert d.planner.sla.state == State.preActive and d.early == Early.none
  d.press(RES)
  d.run(1.)
  assert d.set_speed == 100 and d.planner.camera_limit.accepted is not None
  d.until(600)
  assert d.early == Early.available
  d.press(RES)
  states = []
  while d.to_sign > 0:
    d.step()
    states.append(d.planner.sla.state)
  assert State.preActive not in states and d.set_speed == 70 and 68 < d.kph < 73
  d.run(10.)
  assert d.set_speed == 70 and State.preActive != d.planner.sla.state


def test_a_sign_much_lower_is_red_with_one_sound(monkeypatch):
  d = CameraDrive(monkeypatch, upcoming=0)
  d.sign(70)
  d.run(2.)
  d.press(MINUS)
  d.run(1.)
  assert d.set_speed == 70 and d.sounds == 1 and d.planner.limit_pace.pace == Pace.tooFast
  d.run(20.)
  assert d.sounds == 1 and d.paces[-3:] == [Pace.tooFast, Pace.slowing, Pace.reached]


def test_a_sign_offered_while_the_next_limit_is_already_taken(monkeypatch):
  d = CameraDrive(monkeypatch)
  d.until(650)
  d.press(RES)
  assert d.early == Early.accepted
  d.sign(80)
  d.run(2.)
  assert d.planner.sla.state == State.preActive  # the camera's limit still asks
  d.until(0)
  assert d.set_speed == 70 and d.kph < 75  # not answered: the one that was taken still counts

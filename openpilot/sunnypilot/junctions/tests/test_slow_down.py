import time
from types import SimpleNamespace

import pytest

from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.junctions import Listener, say
from openpilot.sunnypilot.junctions.roads import Junction
from openpilot.sunnypilot.junctions.slow_down import JERK, KPH, LOST_S, MAX_DECEL, MAX_START_M, SAME_M, JunctionPlanner, SlowDown, acceleration

HERE = (0., 0.)


class Drive:
  """Does what it asks for, otherwise it holds the speed"""
  def __init__(self, kph, distance, dt=DT_MDL, **junction):
    self.s, self.v, self.distance, self.dt = SlowDown(dt), kph * KPH, distance, dt
    self.junction, self.known, self.hardest, self.started, self.frame = junction, True, 0., None, 0
    self.others, self.every = [], 4

  def step(self, blinker=0, cancel=False, decel=1.5, changes_lane=False):
    news = None
    if self.known and self.frame % self.every == 0:
      news = [Junction(HERE, d, **j) for d, j in [(self.distance, self.junction), *self.others] if d >= 0.]
    self.frame += 1
    target = self.s.update(news, self.v, blinker, cancel, decel, changes_lane)
    if target is not None:
      a = acceleration(target, self.v)
      self.started = self.started or self.distance
      self.hardest = min(self.hardest, a)
      self.v += min(a, 0.) * self.dt
    self.distance -= self.v * self.dt
    self.others = [(d - self.v * self.dt, j) for d, j in self.others]
    return target

  def until_it_starts(self, **kwargs):
    while self.step(**kwargs) is None:
      assert self.distance > 0.

  def to_junction(self, **kwargs):
    while self.distance > 0.:
      self.step(**kwargs)
    return self


@pytest.mark.parametrize("kph", [50, 70, 100])
@pytest.mark.parametrize("decel", [1.2, 1.5, 1.8])
@pytest.mark.parametrize("junction, speed", [({"ends": True}, 30), ({"sign": "give_way"}, 30), ({"roundabout": True}, 30), ({"sign": "stop"}, 20)])
def test_it_is_slow_enough_at_the_junction(kph, decel, junction, speed):
  d = Drive(kph, 600, **junction).to_junction(decel=decel)
  assert d.v / KPH == pytest.approx(speed, abs=2) and d.hardest > -MAX_DECEL
  assert d.started <= MAX_START_M and d.started < (kph * KPH) ** 2 / 2 / decel + 15
  for _ in range(40):
    d.step(decel=decel)
  assert d.s.target is None


def test_nothing_without_a_reason():
  assert Drive(70, 300, left=True, right=True).to_junction().started is None
  assert Drive(30, 300, ends=True).to_junction().started is None


def test_the_turn_signal():
  for kph in (50, 70, 100):
    assert Drive(kph, 400, right=True).to_junction(blinker=1).v / KPH == pytest.approx(30, abs=2)
  assert Drive(70, 300, right=True).to_junction(blinker=-1).started is None


def test_overtaking():
  d = Drive(85, 312, left=True)
  for _ in range(int(3 / DT_MDL)):
    assert d.step(blinker=-1) is None


@pytest.mark.parametrize("distance", range(40, 260, 20))
def test_changing_lanes(distance):
  d = Drive(70, distance, right=True)  # tapped
  for i in range(int(6 / DT_MDL)):
    assert d.step(blinker=int(i * DT_MDL < 2.5)) is None
  d = Drive(100, distance + 200, right=True)  # moving back in
  for i in range(int(8 / DT_MDL)):
    assert d.step(blinker=-1 if i * DT_MDL < 3 else 1) is None
  d = Drive(50, distance, right=True)
  for _ in range(int(3 / DT_MDL)):
    assert d.step(blinker=1, changes_lane=True) is None


@pytest.mark.parametrize("kph", range(40, 105, 5))
@pytest.mark.parametrize("phase", range(0, 20, 3))
def test_gps_once_a_second(kph, phase):
  d = Drive(kph, 350, ends=True)
  d.every, d.frame = 20, phase
  assert d.to_junction(decel=1.8).v / KPH == pytest.approx(30, abs=3)


def test_the_turn_signal_goes_off():
  d = Drive(70, 140, right=True)
  d.until_it_starts(blinker=1)
  assert d.step(blinker=0) is None


def test_a_road_that_is_too_close_hides_nothing():
  d = Drive(66, 25, right=True)
  d.others = [(130, {"right": True})]
  for _ in range(60):
    d.step(blinker=1)
  assert d.s.target is not None and d.s.target.distance > 40


@pytest.mark.parametrize("lost_at", [100, 30, 10])
def test_the_position_is_lost(lost_at):
  d = Drive(70, 200, ends=True)
  while d.distance > lost_at:
    d.step()
  d.known = False
  while d.distance > 0.:
    assert d.step() is not None
  assert d.v / KPH == pytest.approx(30, abs=2)


def test_it_turned_off_before():
  d = Drive(70, 100, ends=True)
  d.until_it_starts()
  d.junction = {}
  steps = 0
  while d.s.target is not None and steps < 200:
    d.step()
    steps += 1
  assert steps * DT_MDL < LOST_S + 0.5


def test_the_driver_ends_it_for_this_junction_only():
  d = Drive(70, 90, ends=True)
  d.others = [(400, {"roundabout": True})]
  d.until_it_starts()
  d.step(cancel=True)
  while d.distance > -SAME_M:
    assert d.step() is None
  while d.others[0][0] > 0.:
    d.step()
  assert d.v / KPH == pytest.approx(30, abs=2)


def test_what_it_knows_ahead():
  d = Drive(50, 300, sign="stop")
  d.step()
  assert d.s.target is None and [(round(t.speed / KPH), round(t.distance)) for t in d.s.ahead] == [(20, 300)]
  d.known = False
  for _ in range(40):
    d.step()
  assert d.s.ahead == []


def test_too_late():
  assert Drive(100, 40, ends=True).to_junction().started is None


def planner_input(v, gas=False, left=False, right=False):
  return {"carState": SimpleNamespace(vEgo=v, gasPressed=gas, leftBlinker=left, rightBlinker=right), "selfdriveState": SimpleNamespace(personality=1),
          "modelV2": SimpleNamespace(meta=SimpleNamespace(laneChangeState=0))}


def test_the_planner(tmp_path):
  path = tmp_path / "junctions.json"
  p = JunctionPlanner()
  p._listener = Listener(path)
  sm = planner_input(70 * KPH)
  assert p.update(sm, True, False, 0.) is None
  say([Junction(HERE, 90., ends=True)], time.monotonic(), path)
  a = p.update(sm, True, False, 0.)
  assert a == pytest.approx(-JERK * DT_MDL)
  for _ in range(40):
    assert a is not None
    a = p.update(sm, True, False, a)
  assert a is not None and -MAX_DECEL <= a < -1.2
  assert p.update(sm, False, False, 0.) is None  # cruise is off
  say([Junction(HERE, 60., ends=True)], time.monotonic(), path)
  assert p.update(planner_input(70 * KPH, gas=True), True, False, 0.) is None
  for _ in range(10):  # after the gas it doesn't brake again for the same junction
    assert p.update(sm, True, False, 0.) is None
  p.update(sm, False, False, 0.)
  say([Junction(HERE, 85., ends=True)], time.monotonic(), path)
  assert p.update(sm, True, False, 0.) is not None
  assert p.update(sm, True, True, 0.) is None  # +
  assert p.update(sm, True, False, 0.) is None


def test_the_listener(tmp_path):
  path = tmp_path / "junctions.json"
  listener = Listener(path)
  assert listener.take() is None
  say([Junction(HERE, 90., sign="stop")], time.monotonic() - 0.5, path)
  news = listener.take()
  assert news is not None
  junctions, age = news
  assert junctions[0].sign == "stop" and age == pytest.approx(0.5, abs=0.1)
  assert listener.take() is None
  say([Junction(HERE, 90.)], time.monotonic() - 10., path)
  assert listener.take() is None
  for text in ("", "[]", '{"time": 1}', '{"time": null, "junctions": []}'):
    path.write_text(text + " " * len(text))
    assert Listener(path).take() is None

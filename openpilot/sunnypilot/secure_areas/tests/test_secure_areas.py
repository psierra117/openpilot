import itertools
import json
import math
import random
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.common.params import Params
from openpilot.sunnypilot import secure_areas
from openpilot.sunnypilot.secure_areas import build_areas
from openpilot.sunnypilot.secure_areas.areas import EARTH_M_PER_DEG, Areas
from openpilot.sunnypilot.secure_areas.secure_areasd import HZ, LastClearance, VideoGate, measure
from openpilot.system.manager import process_config
from openpilot.system.manager.process_config import managed_processes

LAT, LON = 48., 11.


def at(north, east):
  return LAT + north / EARTH_M_PER_DEG, LON + east / EARTH_M_PER_DEG / math.cos(math.radians(LAT))


@pytest.fixture
def areas():
  """A square of 1 km and an L, both from (0, 0) to the north and east. The L is 5 km further north"""
  square = [at(0, 0), at(1000, 0), at(1000, 1000), at(0, 1000)]
  corner = [at(5000, 0), at(6000, 0), at(6000, 200), at(5200, 200), at(5200, 1000), at(5000, 1000)]
  return Areas(np.array(square + corner), np.array([0, 4]), np.array([47., 10., 49., 12.]))


@pytest.mark.parametrize("north,east,expected", [
  (500, 500, 0), (1, 1, 0), (-300, 500, 300), (500, 1250, 250), (-300, -400, 500), (5100, 500, 0), (5600, 600, 400), (2000, 500, 1000)])
def test_clearance(areas, north, east, expected):
  assert areas.clearance(*at(north, east)) == pytest.approx(expected, abs=3)


@pytest.mark.parametrize("lat,lon", [(46.9, 11.), (48., 12.1), (0., 0.), (math.nan, 11.)])
def test_off_the_map_is_no_clearance(areas, lat, lon):
  assert areas.clearance(lat, lon) == 0.


def test_moving_on_loads_the_areas_there():
  corners = np.array([(0, 0), (1000, 0), (1000, 1000), (0, 1000)])
  points = np.array([(LAT + i * 0.7 + n / EARTH_M_PER_DEG, LON + e / EARTH_M_PER_DEG) for i in range(4) for n, e in corners])
  areas = Areas(points, np.arange(0, 16, 4), np.array([47., 10., 52., 12.]))
  for i in (0, 3, 1, 2, 0):
    assert areas.clearance(LAT + i * 0.7 + 500 / EARTH_M_PER_DEG, LON + 300 / EARTH_M_PER_DEG) == 0.
    assert areas.clearance(LAT + i * 0.7 - 300 / EARTH_M_PER_DEG, LON + 300 / EARTH_M_PER_DEG) == pytest.approx(300, abs=2)
  assert areas.clearance(LAT + 0.35, LON) == 20_000


def fix(position, accuracy=5., has_fix=True, bearing=0.):
  return SimpleNamespace(bearingDeg=bearing, verticalAccuracy=0., latitude=position[0], longitude=position[1], horizontalAccuracy=accuracy, hasFix=has_fix)


def test_a_bad_position_is_none(areas):
  assert measure(areas, fix(at(-1000, 500), 40.), 0.) == (pytest.approx(970, abs=3), False)
  assert measure(areas, fix(at(-1000, 500), 5.), 0.) == (pytest.approx(1000, abs=3), False)
  assert measure(areas, fix(at(-1000, 500), has_fix=False), 0.) is None
  assert measure(areas, fix(at(-1000, 500), 0.), 0.) is None
  assert measure(areas, fix(at(-1000, 500), 500.), 0.) is None
  assert measure(areas, fix((math.nan, 11.)), 0.) is None


def enters(*args):
  measured = measure(*args)
  assert measured is not None
  return measured[1]


@pytest.mark.parametrize("bearing,entering", [(0, True), (30, True), (90, False), (180, False), (270, False), (-30, True)])
def test_entering_depends_on_the_direction(areas, bearing, entering):
  assert enters(areas, fix(at(-30, 500), bearing=bearing), 14.) == entering


@pytest.mark.parametrize("kph", [5, 10, 30, 50, 130, 250])
def test_drive_through(areas, kph):
  v, gate, pos, seen = kph / 3.6, VideoGate(), -max(300., 10. * kph / 3.6), []
  start = pos
  while pos < 1400. + 6. * v:
    pos += v / HZ
    if gate.update(1 / HZ, measure(areas, fix(at(pos, 500)), v), v):
      seen.append(pos)
  assert seen[0] < start + 4 * v
  # stopped when it's inside, but not long before
  assert not [p for p in seen if p + 2. * v > 0. and p < 1020.]
  assert max(p for p in seen if p < 0) > -20 - 3.5 * v and min(p for p in seen if p > 1000) < 1030 + 4 * v


@pytest.mark.parametrize("meters,video", [(8, False), (20, True), (40, True)])
def test_driving_past_the_fence(areas, meters, video):
  gate, v = VideoGate(), 50 / 3.6
  allowed = [gate.update(1 / HZ, measure(areas, fix(at(-meters, east), bearing=90.), v), v) for east in np.arange(-500., 1500., v / HZ)]
  assert allowed[13] and allowed[-1] and all(allowed[13:]) == video


def past_unknown(gate, seconds, v):
  return [gate.update(1 / HZ, None, v) for _ in range(round(seconds * HZ))]


def running_gate(clearance):
  gate = VideoGate()
  for _ in range(20):
    gate.update(1 / HZ, (clearance, False), 10.)
  assert gate.allowed and not gate.in_area
  return gate


def test_shield_only_because_of_an_area():
  gate = VideoGate()
  past_unknown(gate, 10, 10.)
  assert not gate.in_area and not gate.allowed
  gate = running_gate(5000.)
  gate.update(1 / HZ, (30., True), 10.)
  assert gate.in_area and not gate.allowed
  gate.update(1 / HZ, (0., False), 10.)
  past_unknown(gate, 5, 10.)  # lost GPS there
  assert gate.in_area and not gate.allowed
  gate = running_gate(5000.)
  assert not past_unknown(gate, 200, 40.)[-1] and not gate.in_area  # long without GPS: nobody knows


def test_nothing_without_a_position():
  gate = VideoGate()
  assert not any(past_unknown(gate, 500, 0.))
  assert not any(gate.update(1 / HZ, (0., False), 0.) for _ in range(1000))


def saved(value):
  params = Params()
  params.put("LastGPSPositionFused", value if isinstance(value, str) else json.dumps(dict(zip(("latitude", "longitude"), value, strict=True))), block=True)
  return params


def load(areas, tmp_path, value):
  return LastClearance(saved(value), tmp_path / "last.json").load(areas)


def test_starts_with_the_last_position(areas, tmp_path):
  gate = VideoGate(load(areas, tmp_path, at(-2700, 500)))
  assert gate.clearance == pytest.approx(1700, abs=3)
  allowed = past_unknown(gate, 5, 0.)
  assert not allowed[0] and allowed[-1]
  meters = 20. * sum(past_unknown(gate, 200, 20.)) / HZ
  assert 1600 < meters <= 1700  # still without GPS: not into the area
  # GPS says something else
  gate = VideoGate(load(areas, tmp_path, at(-2700, 500)))
  assert not any(gate.update(1 / HZ, (0., False), 0.) for _ in range(100)) and gate.in_area


@pytest.mark.parametrize("value", [(-900, 500), (500, 500), "", "{}", "no json", "[]",
                                   '{"latitude": null, "longitude": 11}', '{"latitude": NaN, "longitude": 11}'])
def test_no_video_after_a_start_close_to_an_area_or_without_a_last_position(areas, tmp_path, value):
  clearance = load(areas, tmp_path, value if isinstance(value, str) else at(*value))
  assert clearance == 0. and not any(past_unknown(VideoGate(clearance), 100, 0.))


def test_the_last_position_can_be_old(areas):
  assert measure(areas, fix(at(-500, 500)), 30., 60.) == (pytest.approx(440, abs=3), False)
  assert enters(areas, fix(at(-130, 500)), 30.) is False and enters(areas, fix(at(-130, 500)), 30., 45.) is True


def test_gps_without_a_horizontal_accuracy(areas):
  gps = fix(at(-1000, 500), 0.)
  gps.verticalAccuracy = 3.
  assert measure(areas, gps, 0.) == (pytest.approx(1000, abs=3), False)


def test_outline_with_a_gap():
  def way(*points):
    return {"type": "way", "role": "outer", "geometry": [{"lat": x, "lon": y} for x, y in points]}
  sides = [way((0, 0), (0, 5), (0, 10)), way((10, 10), (5, 10), (0, 10)), way((10, 10), (10, 5), (10, 0))]
  other = [way((50, 0), (50, 10), (60, 10)), way((60, 10), (60, 0), (50, 0))]
  for order in itertools.permutations([*sides, *other]):
    found = sorted(build_areas.rings({"type": "relation", "members": list(order)}), key=min)
    assert [set(r) for r in found] == [{(0, 0), (0, 5), (0, 10), (5, 10), (10, 10), (10, 5), (10, 0)}, {(50, 0), (50, 10), (60, 10), (60, 0)}]
  # two pieces are missing
  found = build_areas.rings({"type": "relation", "members": [way((0, 1), (0, 9)), way((10, 9), (10, 1)), way((1, 10), (9, 10))]})
  assert len(found) == 1 and len(found[0]) == 6


def test_parked_after_a_long_way_without_gps(areas, tmp_path):
  path, start = tmp_path / "last.json", at(-2700, 500)
  gate, last = VideoGate(1700.), LastClearance(saved(start), path)
  assert last.load(areas) == pytest.approx(1700, abs=3)
  last.save(1700.)  # written at once
  assert last.load(areas) == pytest.approx(1600, abs=3)
  for _ in range(200 * int(HZ)):
    gate.update(1 / HZ, None, 20.)
    last.save(gate.clearance)
    assert last.load(areas) <= gate.clearance
  assert gate.clearance == 0. and LastClearance(Params(), path).load(areas) == 0.
  # a newer position: the next drive had GPS, or the switch was off
  assert load(areas, tmp_path, start) == 0. and LastClearance(saved(at(-3000, 500)), path).load(areas) == pytest.approx(2000, abs=3)
  path.write_text("broken")
  assert load(areas, tmp_path, start) == 0.
  LastClearance(Params(), tmp_path / "missing" / "last.json").save(5.)  # can't be written: goes on


def test_without_gps_it_stops_before_the_nearest_area_can_be_reached():
  meters = 20. * sum(past_unknown(running_gate(1500.), 100, 20.)) / HZ
  assert 1400 < meters <= 1455
  assert all(past_unknown(running_gate(1500.), 500, 0.))  # standing still, for example in a garage


@pytest.fixture
def allowed_until(tmp_path, monkeypatch):
  path = tmp_path / "allowed"
  monkeypatch.setattr(secure_areas, "ALLOWED_UNTIL", path)
  return path


def test_only_while_it_is_said_again(allowed_until, monkeypatch):
  assert not secure_areas.video_allowed()
  now = SimpleNamespace(t=1000.)
  monkeypatch.setattr(secure_areas.time, "monotonic", lambda: now.t)
  secure_areas.allow_video()
  assert secure_areas.video_allowed()
  secure_areas.stop_video()
  assert not secure_areas.video_allowed()
  secure_areas.stop_video()
  secure_areas.allow_video()
  now.t += secure_areas.VALID_S + 0.1
  assert not secure_areas.video_allowed()
  for content in ("", "nan", "x", "1e99", "inf"):
    allowed_until.write_text(content)
    assert not secure_areas.video_allowed()


class FakeManager:
  """ensure_running() with real start and stop rules, a process needs a round to end"""
  def __init__(self, monkeypatch, allowed_until):
    self.params, self.CP, self.path = Params(), SimpleNamespace(notCar=False), allowed_until
    self.names = [n for n in managed_processes if n in ("loggerd", "encoderd", "secure_areasd")]
    self.running: dict[str, int] = {}
    self.round, self.started = 0, []
    monkeypatch.setattr(process_config, "recording", secure_areas.Recording(lambda: "loggerd" in self.running))

  def step(self, onroad=True, allowed=False, setting=True):
    self.round += 1
    self.params.put_bool(secure_areas.PARAM, setting, block=True)
    secure_areas.allow_video() if allowed else self.path.unlink(missing_ok=True)
    run = [n for n in self.names if managed_processes[n].should_run(onroad, self.params, self.CP)]
    for name in self.names:
      if name not in run:
        self.running.pop(name, None)
    for name in run:
      if name not in self.running:
        self.running[name] = self.round
    return set(self.running)


@pytest.fixture
def manager(allowed_until, monkeypatch):
  return FakeManager(monkeypatch, allowed_until)


def test_setting_off_is_as_before(manager):
  assert manager.names.index("loggerd") < manager.names.index("encoderd")
  assert manager.step(onroad=False, setting=False) == set()
  for _ in range(5):
    assert manager.step(setting=False) == {"loggerd", "encoderd"}
  assert manager.running == {"loggerd": 2, "encoderd": 2}
  assert manager.step(onroad=False, setting=False) == set()


def test_only_the_log_until_video_is_allowed(manager):
  for _ in range(5):
    assert manager.step() == {"loggerd", "secure_areasd"}
  assert "loggerd" not in manager.step(allowed=True)
  for _ in range(5):
    assert manager.step(allowed=True) == {"loggerd", "encoderd", "secure_areasd"}
  assert manager.running["loggerd"] == manager.running["encoderd"]
  assert manager.step() == {"secure_areasd"}  # a new loggerd, the last video is finished
  loggerd = manager.round + 1
  for _ in range(5):
    assert manager.step() == {"loggerd", "secure_areasd"} and manager.running["loggerd"] == loggerd


def test_encoderd_never_starts_later_than_loggerd(manager):
  rng = random.Random(1)
  state = [True, False, True]
  for _ in range(3000):
    state = [s if rng.random() < 0.8 else rng.random() < 0.6 for s in state]
    running = manager.step(*state)
    onroad, allowed, setting = state
    if "encoderd" in running:
      assert manager.running["loggerd"] == manager.running["encoderd"]
      assert onroad and (allowed or not setting)


def test_without_a_log_encoderd_runs_as_before(manager):
  manager.CP.notCar = True
  manager.params.put_bool("DisableLogging", True, block=True)
  assert manager.step(setting=False) == {"encoderd"}
  assert manager.step() == {"secure_areasd"}


def test_rings():
  def way(*points, role="outer"):
    return {"type": "way", "role": role, "geometry": [{"lat": a, "lon": b} for a, b in points]}
  closed = way((0, 0), (0, 1), (1, 1), (0, 0))
  assert [len(r) for r in build_areas.rings(closed)] == [3]
  split = {"type": "relation", "members": [way((0, 0), (0, 1)), way((1, 1), (0, 1)), way((1, 1), (0, 0)), way((.1, .1), (.2, .2), (.1, .1), role="inner")]}
  assert [sorted(r) for r in build_areas.rings(split)] == [[(0, 0), (0, 1), (1, 1)]]
  assert build_areas.rings(way((0, 0), (0, 1))) == []


def test_file(tmp_path, areas):
  path = tmp_path / "areas.npz"
  np.savez_compressed(path, points=areas.points, starts=areas.starts, box=areas.box)
  assert Areas.load(path).clearance(*at(-300, 500)) == pytest.approx(300, abs=3)
  np.savez_compressed(path, points=np.zeros((0, 2)), starts=np.zeros(0), box=areas.box)
  with pytest.raises(ValueError):
    Areas.load(path)

import json
import os
import time
from pathlib import Path

import numpy as np
import pytest

from openpilot.common.params import Params
from openpilot.sunnypilot.secure_areas import build_areas, update_areas
from openpilot.sunnypilot.secure_areas.areas import Areas
from openpilot.sunnypilot.secure_areas.update_areas import DEFAULT_BOX, MAX_AGE_S, Updater, contains, region_box, reload_file, with_margin

NOW = 1_800_000_000.
OTHER = (40., -5., 45., 2.)


class World:
  def __init__(self, path: Path):
    self.path, self.count, self.fails, self.builds = path, 20, False, []
    self.now, self.clock = NOW, 1000.
    self.params = Params()
    for key in ("OsmLocationName", "OsmStateName", "OsmDownloadedDate", "SecureAreasStatus"):
      self.params.remove(key)
    self.restart()

  def restart(self):
    self.updater = Updater(self.params, self.path, self._build, lambda country, state: DEFAULT_BOX if country == "DE" else OTHER)

  def _build(self, box):
    self.builds.append(box)
    self.status_while_downloading = self.status
    if self.fails:
      raise OSError("no answer")
    corners = np.array([(0., 0.), (0., 0.01), (0.01, 0.01)])
    points = np.concatenate([corners + (box[0] + 1 + i * 0.02, box[1] + 1) for i in range(self.count)])
    return points, np.arange(0, 3 * self.count, 3), []

  def step(self, seconds=10., online=True, metered=False):
    self.now, self.clock = self.now + seconds, self.clock + seconds
    updated = self.updater.step(self.now, self.clock, online, metered)
    if updated:
      os.utime(self.path, (self.now, self.now))
    return updated

  @property
  def status(self):
    return self.params.get("SecureAreasStatus", return_default=True)

  def choose(self, country):
    self.params.put("OsmLocationName", country, block=True)

  def update_maps(self):
    self.now += 1.
    self.params.put("OsmDownloadedDate", str(self.now), block=True)


@pytest.fixture
def world(tmp_path):
  return World(tmp_path / "new" / "areas.npz")


def test_downloads_once_for_the_country(world):
  assert not world.step() and world.builds == []  # no country, no file
  world.choose("DE")
  assert not world.step(online=False)
  assert world.step() and len(Areas.load(world.path).starts) == 20
  assert not world.step() and world.builds == [DEFAULT_BOX]
  assert list(world.path.parent.iterdir()) == [world.path]


def test_again_when_somebody_wants_it(world):
  world.choose("DE")
  world.step()
  for fails in (True, False):  # the second time it doesn't wait for the next try
    world.fails = fails
    reload_file(world.path).touch()
    os.utime(reload_file(world.path), (world.now + 1., world.now + 1.))
    assert world.step() is not fails and ("failed" in world.status) == fails
  assert not world.step() and len(world.builds) == 3 and len(Areas.load(world.path).starts) == 20


def test_again_when_something_changed(world):
  world.choose("DE")
  world.step()
  world.update_maps()
  assert world.step() and not world.step()
  assert not world.step(MAX_AGE_S - 100.)
  assert world.step(200.) and not world.step()
  world.choose("ES")
  assert world.step() and world.builds[-1] == OTHER and not world.step()
  world.restart()
  assert not world.step()


def test_keeps_a_larger_box_and_works_without_a_country(world):
  larger = (44., 5., 56., 18.)
  points, starts, _ = world._build(larger)
  update_areas.save(world.path, points, starts, larger)
  os.utime(world.path, (NOW, NOW))
  assert not world.step()
  world.choose("DE")
  assert not world.step()
  assert world.step(MAX_AGE_S) and world.builds[-1] == larger


def test_a_failure_keeps_the_old_file(world):
  world.choose("DE")
  world.step()
  before = world.path.read_bytes()
  world.fails = True
  world.update_maps()
  tries = []
  for _ in range(6 * 60 * 4):  # 4 hours
    n = len(world.builds)
    assert not world.step()
    if len(world.builds) > n:
      tries.append(world.clock)
  assert np.diff(tries).tolist() == [600., 1200., 2400., 4800.]
  assert world.path.read_bytes() == before
  world.fails = False
  world.update_maps()  # the driver asks for it: doesn't wait
  assert world.step()


@pytest.mark.parametrize("count,kept", [(0, True), (17, True), (18, False), (30, False)])
def test_far_fewer_areas_are_refused(world, count, kept):
  world.choose("DE")
  world.step()
  world.count = count
  world.update_maps()
  if count == 0:
    world.updater._build = lambda box: (np.zeros((0, 2)), np.zeros(1), [])
  assert world.step() != kept
  assert len(Areas.load(world.path).starts) == (20 if kept else count)


def test_status_for_the_settings(world):
  assert world.status == "No areas yet"
  world.choose("DE")
  world.fails = True
  world.step()
  assert world.status == "Download failed, no areas yet"
  world.fails = False
  world.step(600.)
  world.step()
  date = time.strftime("%b %d, %Y", time.localtime(world.path.stat().st_mtime))
  assert world.status.isascii()  # the font on the comma four has no other characters
  assert world.status_while_downloading == "Downloading..." and world.status == f"{date}: 20 in DE, AT, CH"
  world.restart()
  world.step(online=False)
  assert world.status == f"{date}: 20 in DE, AT, CH"
  world.fails = True
  world.choose("ES")
  world.step()
  assert world.status == f"{date}: update failed"  # still the old ones
  world.fails = False
  world.step(600.)
  world.step()
  assert world.status.endswith(": 20 in ES")


def test_status_when_the_car_is_turned_on_during_a_download(world):
  def interrupted(box):
    raise KeyboardInterrupt
  world.choose("DE")
  world.updater._build = interrupted
  with pytest.raises(KeyboardInterrupt):
    world.step()
  assert world.status == "No areas yet"


def test_status_of_a_file_without_a_region(world):
  points, starts, _ = world._build(DEFAULT_BOX)
  update_areas.save(world.path, points, starts, DEFAULT_BOX)
  world.step(online=False)
  assert world.status.endswith(": 20 in DE, AT, CH")


def test_a_broken_file_is_replaced(world):
  world.choose("DE")
  world.path.parent.mkdir()
  world.path.write_bytes(b"broken")
  assert world.step() and len(Areas.load(world.path).starts) == 20


def test_metered_only_the_first_time(world):
  world.choose("DE")
  assert world.step(metered=True)
  world.update_maps()
  assert not world.step(metered=True) and world.step()


def test_clock_not_set_or_maps_from_the_future(world):
  world.choose("DE")
  world.now = 1000.
  assert not world.step()
  world.now = NOW
  assert world.step()
  world.params.put("OsmDownloadedDate", str(NOW * 2), block=True)
  assert not world.step() and not world.step()


def test_a_region_that_is_too_large(world):
  world.choose("DE")
  world.updater._get_box = lambda *a: (40., 20., 80., 180.)
  assert not world.step() and world.builds == [] and not world.path.exists()


def test_boxes(monkeypatch):
  def answer(url, timeout):
    data = {"ES": 1., "DE": 2.} if "nation" in url else {"CA": 3.}
    return Response({k: {"bounding_box": {"min_lat": v, "min_lon": v, "max_lat": v + 1, "max_lon": v + 1}} for k, v in data.items()})
  monkeypatch.setattr(update_areas.urllib.request, "urlopen", answer)
  assert region_box("DE", "All") == region_box("AT", "") == DEFAULT_BOX
  assert region_box("ES", "All") == with_margin((1., 1., 2., 2.)) and contains(region_box("ES", ""), (0.6, 0.6, 2.4, 2.4))
  assert region_box("US", "CA") == with_margin((3., 3., 4., 4.))


class Response:
  def __init__(self, data):
    self.data = data

  def __enter__(self):
    return self

  def __exit__(self, *a):
    pass

  def read(self, *a):
    return json.dumps(self.data).encode()


def test_build(monkeypatch):
  square = [{"lat": a, "lon": b} for a, b in ((0, 0), (0, 1), (1, 1), (0, 0))]
  way = {"type": "way", "id": 1, "tags": {"landuse": "military"}, "geometry": square}
  answers = [{"remark": "out of memory", "elements": []}, {"elements": []}, "no json",
             {"osm3s": {"timestamp_osm_base": "x"}, "elements": [way, {**way, "id": 2, "tags": {"military": "base", "disused": "yes"}}]},
             {"osm3s": {"timestamp_osm_base": "x"}, "elements": [way, {**way, "id": 3, "geometry": square[:2]}]}]
  monkeypatch.setattr(build_areas.time, "sleep", lambda s: None)

  def answer(request, timeout):
    data = answers.pop(0)
    response = Response(data)
    if isinstance(data, str):
      response.read = lambda *a: data.encode()
    return response
  monkeypatch.setattr(build_areas.urllib.request, "urlopen", answer)
  points, starts, lost = build_areas.build((0., 0., 3., 7.))
  assert len(points) == 3 and starts.tolist() == [0] and len(lost) == 1 and not answers

  answers[:] = [{"remark": "busy"}] * 10
  with pytest.raises(OSError):
    build_areas.build((0., 0., 3., 3.))
  assert len(answers) == 5

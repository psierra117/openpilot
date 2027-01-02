import os

import numpy as np
import pytest

from openpilot.common.params import Params
from openpilot.sunnypilot.junctions import update_signs
from openpilot.sunnypilot.junctions.roads import point_key
from openpilot.sunnypilot.junctions.signs import SignMap
from openpilot.sunnypilot.junctions.update_signs import Updater, read_state
from openpilot.sunnypilot.secure_areas.update_areas import MAX_AGE_S, reload_file

BOX = (10., 20., 13., 23.)
NOW = 1_800_000_000.


def elements(n=20):
  return [{"id": i, "lat": 10.5 + i * 0.01, "lon": 20.5, "tags": {"highway": "stop", "direction": ("forward", "77", "both")[i % 3]}} for i in range(n)]


def test_save_and_load(tmp_path):
  path = tmp_path / "new" / "signs.npz"
  SignMap.from_elements(elements() + elements(), BOX).save(path)
  signs = SignMap.load(path)
  assert len(signs.points) == 20
  assert signs.around(10.5, 20.5, 1500.) == {point_key((10.5, 20.5)): ("stop", "forward"), point_key((10.51, 20.5)): ("stop", "")}
  assert SignMap.from_elements([], BOX).around(10.5, 20.5, 1500.) == {}


class World:
  def __init__(self, path):
    self.path, self.n, self.fails, self.downloads, self.now, self.clock = path, 20, False, 0, NOW, 0.
    self.params = Params()
    for key in ("OsmLocationName", "OsmStateName", "OsmDownloadedDate"):
      self.params.remove(key)
    self.updater = Updater(self.params, path, self.download, lambda country, state: BOX)

  def download(self, box):
    self.downloads += 1
    if self.fails:
      raise OSError("no answer")
    return SignMap.from_elements(elements(self.n), box)

  def step(self, seconds=10., online=True, metered=False):
    self.now, self.clock = self.now + seconds, self.clock + seconds
    updated = self.updater.step(self.now, self.clock, online, metered)
    if updated:
      os.utime(self.path, (self.now, self.now))
    return updated


@pytest.fixture
def world(tmp_path):
  return World(tmp_path / "signs.npz")


def test_updates(world):
  assert not world.step() and not world.downloads  # no country
  world.params.put("OsmLocationName", "DE", block=True)
  assert not world.step(online=False) and world.step() and not world.step()
  world.params.put("OsmDownloadedDate", str(world.now + 5.), block=True)
  assert world.step() and not world.step()
  assert not world.step(MAX_AGE_S + 60., metered=True) and world.step()
  assert world.downloads == 3


def test_failures(world):
  world.params.put("OsmLocationName", "DE", block=True)
  world.fails = True
  assert not world.step() and not world.step() and world.downloads == 1
  world.fails = False
  assert world.step(700.)
  world.n = 5
  assert not world.step(MAX_AGE_S + 60.) and len(SignMap.load(world.path).points) == 20


def test_download(monkeypatch):
  asked = []
  monkeypatch.setattr(update_signs, "ask", lambda query, say: asked.append(query) or elements(3))
  signs = update_signs.download(BOX, pause=0.)
  assert len(asked) == 4 and "(10.0,20.0,12.0,22.0)" in asked[0] and len(signs.points) == 3
  assert np.array_equal(signs.box, BOX)


def test_reload_and_what_the_page_shows(world):
  world.params.put("OsmLocationName", "DE", block=True)
  assert world.step() and read_state(world.path) == {"busy": False, "failed": False, "region": "DE, AT, CH"}

  def ask():
    reload_file(world.path).touch()
    os.utime(reload_file(world.path), (world.now + 1., world.now + 1.))
  ask()
  world.fails = True
  assert not world.step() and read_state(world.path)["failed"] and world.downloads == 2
  world.fails = False
  ask()  # doesn't wait for the next try
  assert world.step() and not read_state(world.path)["failed"] and not world.step()

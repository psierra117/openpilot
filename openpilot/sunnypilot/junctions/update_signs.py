#!/usr/bin/env python3
"""
Keeps the signs up to date while the car is off (© OpenStreetMap contributors, ODbL).

For the country chosen for sunnypilot's maps, when there is no file yet, after another country was chosen or the maps were updated,
and every 30 days. The old file stays until the new one is complete. OpenStreetMap gets the box around the country, never the position.
"""
import time
from pathlib import Path

import numpy as np

from openpilot.cereal import log, messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.junctions import SIGNS_FILE
from openpilot.sunnypilot.junctions.signs import QUERY, SignMap
from openpilot.sunnypilot.secure_areas.build_areas import ask, tiles
from openpilot.sunnypilot.secure_areas.update_areas import FIRST_RETRY_S, INTERVAL_S, MAX_AGE_S, MAX_RETRY_S, MIN_KEPT, VALID_TIME, contains, region_box

NetworkType = log.DeviceState.NetworkType

TILE = 2.  # degrees
MAX_TILES = 250  # don't ask OpenStreetMap for a whole continent
PAUSE_S = 2.  # between two questions


def download(box, pause: float = PAUSE_S) -> SignMap:
  elements = []
  for south, west, north, east in tiles(box, TILE):
    elements += [{k: e[k] for k in ("id", "lat", "lon", "tags")} for e in
                 ask(f"[out:json][timeout:120];{QUERY}({south},{west},{north},{east});out body qt;", lambda text: None)]
    time.sleep(pause)
  return SignMap.from_elements(elements, box)


class Updater:
  def __init__(self, params: Params, path: Path = SIGNS_FILE, download_signs=download, get_box=region_box):
    self._params, self._path, self._download, self._get_box = params, path, download_signs, get_box
    self._retry_s, self._next_try = FIRST_RETRY_S, 0.
    self._failed_for: tuple | None = None
    self._checked: tuple | None = None  # there's nothing to do for these

  def _wanted(self) -> tuple[str, str, float]:
    try:
      maps_updated = float(self._params.get("OsmDownloadedDate") or 0.)
    except ValueError:
      maps_updated = 0.
    return self._params.get("OsmLocationName") or "", self._params.get("OsmStateName") or "", maps_updated

  def _installed(self) -> tuple[SignMap | None, float]:
    try:
      return SignMap.load(self._path), self._path.stat().st_mtime
    except Exception:  # none, or a broken one
      return None, 0.

  def step(self, now: float, clock: float, online: bool, metered: bool) -> bool:
    """clock: seconds that never jump. Returns whether there's a new file"""
    wanted = self._wanted()
    if not online or now < VALID_TIME or not wanted[0]:
      return False
    if self._failed_for != wanted:  # the driver changed something: not the time to wait
      self._retry_s, self._next_try = FIRST_RETRY_S, 0.
    if clock < self._next_try or self._checked == (*wanted, metered, int(now // MAX_AGE_S), self._path.is_file()):
      return False
    try:
      updated = self._update(wanted, now, metered)
      self._failed_for = None
      self._checked = (*wanted, metered, int(now // MAX_AGE_S), self._path.is_file())
      return updated
    except Exception as e:
      self._failed_for, self._next_try = wanted, clock + self._retry_s
      cloudlog.error(f"junction signs: update failed, again in {self._retry_s / 60:.0f} min: {type(e).__name__}: {e}")
      self._retry_s = min(2 * self._retry_s, MAX_RETRY_S)
      return False

  def _update(self, wanted: tuple[str, str, float], now: float, metered: bool) -> bool:
    country, state, maps_updated = wanted
    old, made = self._installed()
    if metered and old is not None:
      return False
    box = self._get_box(country, state)
    if old is not None and contains(old.box, box) and made >= min(maps_updated, now) and now - made < MAX_AGE_S:
      return False
    if len(tiles(box, TILE)) > MAX_TILES:
      raise ValueError("the region is too large")
    cloudlog.info("junction signs: downloading")
    new = self._download(box)
    if old is not None and np.array_equal(old.box, new.box) and len(new.points) < MIN_KEPT * len(old.points):
      raise ValueError(f"only {len(new.points)} signs instead of {len(old.points)}, kept the old ones")
    new.save(self._path)
    cloudlog.info(f"junction signs: updated, {len(new.points)} signs")
    return True


def main() -> None:
  updater = Updater(Params())
  sm = messaging.SubMaster(["deviceState"])
  while True:
    sm.update(0)
    device = sm["deviceState"]
    online = sm.alive["deviceState"] and device.networkType != NetworkType.none
    updater.step(time.time(), time.monotonic(), online, device.networkMetered)  # noqa: TID251
    time.sleep(INTERVAL_S)


if __name__ == "__main__":
  main()

#!/usr/bin/env python3
"""
Keeps the area file up to date while the car is off (© OpenStreetMap contributors, ODbL).

The areas aren't in sunnypilot's maps, but the country chosen there decides which ones are downloaded: when there is no file yet,
after another country was chosen or the maps were updated, and every 30 days. The old file stays until the new one is complete.
OpenStreetMap gets the box around the country, never the position. The log says how many areas there are, not which ones.
"""
import json
import math
import os
import time
import urllib.request
from pathlib import Path

import numpy as np

from openpilot.cereal import log, messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.secure_areas import AREAS_FILE, STATUS_PARAM
from openpilot.sunnypilot.secure_areas.areas import Areas
from openpilot.sunnypilot.secure_areas.build_areas import DEFAULT_BOX, build, tiles

NetworkType = log.DeviceState.NetworkType

BOXES_URL = "https://raw.githubusercontent.com/pfeiferj/openpilot-mapd/main/"  # the ones sunnypilot's maps use
TOGETHER = ("DE", "AT", "CH")  # one box for these, a drive across the border keeps its video
MARGIN_M = 50_000.
MAX_TILES = 80  # don't ask OpenStreetMap for a whole continent
MAX_AGE_S = 30 * 24 * 3600.
MIN_KEPT = 0.9  # fewer areas than that in the same box: something is wrong with the new ones
INTERVAL_S = 10.
FIRST_RETRY_S, MAX_RETRY_S = 600., 24 * 3600.
VALID_TIME = 1_767_225_600.  # 2026: before that the clock isn't set yet

Box = tuple[float, float, float, float]  # south, west, north, east


def with_margin(box: Box) -> Box:
  south, west, north, east = box
  lat = MARGIN_M / 111_195.
  lon = lat / max(0.1, math.cos(math.radians(max(abs(south), abs(north)))))
  return (round(max(-90., south - lat), 2), round(max(-180., west - lon), 2), round(min(90., north + lat), 2), round(min(180., east + lon), 2))


def region_box(country: str, state: str) -> Box:
  if country in TOGETHER:
    return DEFAULT_BOX
  by_state = country == "US" and state and state.lower() != "all"
  with urllib.request.urlopen(BOXES_URL + ("us_states_bounding_boxes.json" if by_state else "nation_bounding_boxes.json"), timeout=20) as response:
    box = json.load(response)[state if by_state else country]["bounding_box"]
  return with_margin((float(box["min_lat"]), float(box["min_lon"]), float(box["max_lat"]), float(box["max_lon"])))


def contains(outer, inner) -> bool:
  return bool(outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3])


def region_name(country: str, state: str) -> str:
  if country in TOGETHER:
    return ", ".join(TOGETHER)
  return f"US {state}" if country == "US" and state and state.lower() != "all" else country


def reload_file(path: Path) -> Path:
  """Somebody wants them again when this was written later than the file itself (local_link)"""
  return path.with_name("reload")


def asked_at(path: Path) -> float:
  try:
    return reload_file(path).stat().st_mtime
  except OSError:
    return 0.


def save(path: Path, points, starts, box, region: str = "") -> None:
  path.parent.mkdir(parents=True, exist_ok=True)
  tmp = path.with_suffix(".tmp")
  with open(tmp, "wb") as f:
    np.savez_compressed(f, points=points, starts=starts, box=np.array(box), region=np.array(region))
    f.flush()
    os.fsync(f.fileno())
  Areas.load(tmp)  # raises if it can't be used
  tmp.replace(path)


class Updater:
  def __init__(self, params: Params, path: Path = AREAS_FILE, build_areas=build, get_box=region_box):
    self._params, self._path, self._build, self._get_box = params, path, build_areas, get_box
    self._region: tuple[str, str] | None = None
    self._box: Box | None = None
    self._retry_s, self._next_try = FIRST_RETRY_S, 0.
    self._failed_for: tuple | None = None
    self._loaded: tuple[tuple | None, Areas | None] = (None, None)
    self._shown: str | None = None

  def _installed(self) -> tuple[Areas | None, float]:
    try:
      stat = self._path.stat()
    except OSError:
      return None, 0.
    key = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    if key != self._loaded[0]:
      try:
        self._loaded = key, Areas.load(self._path)
      except Exception:  # a broken one
        self._loaded = key, None
    return self._loaded[1], stat.st_mtime

  def _show(self, downloading: bool = False) -> None:
    """For the settings: from when the areas are, for which countries and how many. Not which ones"""
    areas, made = self._installed()
    if downloading:
      text = "Downloading..."
    elif areas is None:
      text = "Download failed, no areas yet" if self._failed_for is not None else "No areas yet"
    else:
      # files from before the region was saved
      region = areas.region or (", ".join(TOGETHER) if np.array_equal(areas.box, DEFAULT_BOX) else "")
      date = time.strftime("%b %d, %Y", time.localtime(made))
      count = f"{len(areas.starts)} in {region}" if region else f"{len(areas.starts)} areas"
      text = f"{date}: {'update failed' if self._failed_for is not None else count}"  # two lines on the comma four
    if text != self._shown:
      self._params.put(STATUS_PARAM, text, block=True)
      self._shown = text

  def _chosen(self) -> tuple[str, str]:
    return self._params.get("OsmLocationName") or "", self._params.get("OsmStateName") or ""

  def _maps_updated(self) -> float:
    """Or when somebody wanted them again"""
    try:
      return max(float(self._params.get("OsmDownloadedDate") or 0.), asked_at(self._path))
    except ValueError:
      return asked_at(self._path)

  def step(self, now: float, clock: float, online: bool, metered: bool) -> bool:
    """clock: seconds that never jump. Returns whether there's a new file"""
    try:
      return self._step(now, clock, online, metered)
    finally:  # also when the car is turned on during a download
      self._show()

  def _step(self, now: float, clock: float, online: bool, metered: bool) -> bool:
    if not online or now < VALID_TIME:
      return False
    region, updated = self._chosen(), self._maps_updated()
    if self._failed_for != (region, updated):  # the driver changed something: not the time to wait
      self._retry_s, self._next_try = FIRST_RETRY_S, 0.
    if clock < self._next_try:
      return False
    try:
      return self._update(region, updated if updated <= now else 0., now, metered)
    except Exception as e:
      self._failed_for, self._next_try = (region, updated), clock + self._retry_s
      cloudlog.error(f"secure areas: update failed, again in {self._retry_s / 60:.0f} min: {type(e).__name__}: {e}")
      self._retry_s = min(2 * self._retry_s, MAX_RETRY_S)
      return False

  def _update(self, region: tuple[str, str], maps_updated: float, now: float, metered: bool) -> bool:
    old, made = self._installed()
    if metered and old is not None:
      return False
    if region != self._region:
      self._box = self._get_box(*region) if region[0] else None
      self._region = region
    # without a country the file's own box is kept, and so is a larger one that somebody made
    box = self._box
    if old is not None and (box is None or contains(old.box, box)):
      box = tuple(float(x) for x in old.box)
      if made >= maps_updated and now - made < MAX_AGE_S:
        return False
    if box is None:
      return False
    if len(tiles(box)) > MAX_TILES:
      raise ValueError("the region is too large")

    cloudlog.info("secure areas: downloading")
    self._show(downloading=True)
    points, starts, _ = self._build(box)
    if old is not None and np.array_equal(old.box, box) and len(starts) < MIN_KEPT * len(old.starts):
      raise ValueError(f"only {len(starts)} areas instead of {len(old.starts)}, kept the old ones")
    save(self._path, points, starts, box, region_name(*region))
    self._failed_for, self._retry_s = None, FIRST_RETRY_S
    cloudlog.info(f"secure areas: updated, {len(starts)} areas")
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

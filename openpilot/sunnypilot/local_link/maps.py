"""The three things that come from OpenStreetMap: sunnypilot's maps (mapd), the secure areas and the signs for junctions.
How many there are and from when, never where"""
import json
import threading
import time
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.junctions import PARAM as SIGNS_PARAM, SIGNS_FILE
from openpilot.sunnypilot.junctions.signs import SignMap
from openpilot.sunnypilot.junctions.update_signs import read_state
from openpilot.sunnypilot.local_link import Refused
from openpilot.sunnypilot.secure_areas import AREAS_FILE, PARAM as AREAS_PARAM, STATUS_PARAM
from openpilot.sunnypilot.secure_areas.areas import Areas
from openpilot.sunnypilot.secure_areas.build_areas import DEFAULT_BOX
from openpilot.sunnypilot.secure_areas.update_areas import TOGETHER, VALID_TIME, region_box, reload_file

MAP_SERVER = "https://map-data.pfeifer.dev/offline"  # where mapd gets its maps
TILE = 2  # degrees, one file on the server
ASK_AGAIN_S, RETRY_S, TIMEOUT_S = 6 * 3600., 600., 15
STATE_FILE = Path("/data/local_link/maps.json")
SETTLED_S = 2.  # when a download starts, the progress of the last one is still there for a moment


def published(country: str, state: str) -> float:
  """When the maps on the server were made. Asks for the tile in the middle of the country, never for the position"""
  south, west, north, east = region_box(country, state)
  lat, lon = (int((low + high) / 2 // TILE * TILE) for low, high in ((south, north), (west, east)))
  with urllib.request.urlopen(urllib.request.Request(f"{MAP_SERVER}/{lat}/{lon}.tar.gz", method="HEAD"), timeout=TIMEOUT_S) as response:
    return parsedate_to_datetime(response.headers["Last-Modified"]).timestamp()


class Counted:
  """How many are in a file. Only read again when there is a new one"""
  def __init__(self, path: Path, read):
    self.path, self._read = path, read
    self._seen: tuple | None = None
    self._found: dict = {}

  def get(self) -> dict:
    try:
      stat = self.path.stat()
      if (seen := (stat.st_mtime_ns, stat.st_size, stat.st_ino)) != self._seen:
        self._found = {**self._read(self.path), "loaded": round(stat.st_mtime)}
        self._seen = seen
    except Exception:  # none, or a broken one
      self._found, self._seen = {}, None
    return self._found


def read_areas(path: Path) -> dict:
  areas = Areas.load(path)
  region = areas.region or (", ".join(TOGETHER) if tuple(areas.box) == DEFAULT_BOX else "")  # files from before the region was saved
  return {"count": len(areas.starts), "region": region}


def read_signs(path: Path) -> dict:
  return {"count": len(SignMap.load(path).points)}


class Maps:
  def __init__(self, params: Params, mem_params: Params, areas: Path = AREAS_FILE, signs: Path = SIGNS_FILE, ask=published, state_file: Path = STATE_FILE):
    self._params, self._mem, self._ask, self._state_file = params, mem_params, ask, state_file
    self._done_since: tuple[float, float] | None = None
    self._areas, self._signs = Counted(areas, read_areas), Counted(signs, read_signs)
    self._asked_for: tuple[str, str] | None = None
    self._next_ask = 0.
    self._published: float | None = None
    self._thread: threading.Thread | None = None

  def _region(self) -> tuple[str, str]:
    return self._params.get("OsmLocationName") or "", self._params.get("OsmStateName", return_default=True) or ""

  def ask_server(self, clock: float) -> None:
    """In the background, the page mustn't wait for it"""
    region = self._region()
    if region != self._asked_for:
      self._next_ask, self._published = 0., None
    if not region[0] or clock < self._next_ask or (self._thread is not None and self._thread.is_alive()):
      return
    self._asked_for, self._next_ask = region, clock + RETRY_S

    def ask():
      try:
        found = self._ask(*region)
      except Exception as e:  # no internet, or no such tile
        cloudlog.info(f"local link: map server, {type(e).__name__}")
        return
      if region == self._asked_for:
        self._published, self._next_ask = found, clock + ASK_AGAIN_S

    self._thread = threading.Thread(target=ask, daemon=True)
    self._thread.start()

  def _downloading(self) -> bool:
    return bool(self._mem.get("OSMDownloadLocations")) or self._params.get_bool("OsmDbUpdatesCheck")

  def _complete(self, started: float, all_there: bool, clock: float) -> bool:
    """Whether the download that started then was seen to be complete. mapd only notes when one starts, and its progress is gone after a restart"""
    try:
      known = json.loads(self._state_file.read_text()).get("complete")
    except (OSError, ValueError, AttributeError):
      known = None
    if known == started:
      return True
    if not all_there or not started:
      self._done_since = None
    elif self._done_since is None or self._done_since[0] != started:
      self._done_since = started, clock
    elif clock - self._done_since[1] >= SETTLED_S:
      try:
        self._state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._state_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"complete": started}))
        tmp.replace(self._state_file)
        return True
      except OSError:
        cloudlog.exception("local link: state of the maps")
    return False

  def state(self, clock: float) -> dict:
    country = self._region()[0]
    title = " ".join(t for t in (self._params.get("OsmLocationTitle") or country, self._params.get("OsmStateTitle") if country == "US" else "") if t)
    try:
      started = float(self._params.get("OsmDownloadedDate") or 0.)
    except ValueError:
      started = 0.
    progress = self._params.get("OSMDownloadProgress") or {}
    total, done = int(progress.get("total_files") or 0), int(progress.get("downloaded_files") or 0)
    busy = self._downloading()
    mapd = {"region": title, "loaded": round(started) if started > VALID_TIME else None, "published": self._published and round(self._published),
            "busy": busy, "total": total, "done": done, "failed": not busy and done < total,
            "complete": self._complete(started, not busy and 0 < total <= done, clock)}

    text = self._params.get(STATUS_PARAM) or ""
    areas = {"on": self._params.get_bool(AREAS_PARAM), "busy": text.startswith("Downloading"), "failed": "failed" in text, **self._areas.get()}
    said = read_state(self._signs.path)
    signs = {"on": self._params.get_bool(SIGNS_PARAM), "busy": said.get("busy") is True, "failed": said.get("failed") is True,
             "region": said.get("region") or "", **self._signs.get()}
    for part in (areas, signs):  # its process isn't running, so this isn't true any more
      if not part["on"]:
        part["busy"] = False
    return {"mapd": mapd, "areas": areas, "signs": signs}

  def reload(self, what) -> None:
    if not self._params.get_bool("IsOffroad"):
      raise Refused("driving")
    if not self._params.get("OsmLocationName"):
      raise Refused("region")
    if what == "mapd":
      if self._downloading():
        raise Refused("busy")
      self._params.put_bool("OsmDbUpdatesCheck", True, block=True)
      return
    if what not in ("areas", "signs"):
      raise Refused("unknown")
    param, path = (AREAS_PARAM, self._areas.path) if what == "areas" else (SIGNS_PARAM, self._signs.path)
    if not self._params.get_bool(param):
      raise Refused("off")
    file = reload_file(path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(str(round(time.time())))  # noqa: TID251

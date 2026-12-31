"""
Slow Down for Junctions (JunctionSlowDown): slows the car down for a junction before the driving model sees it.

roads.py            the roads and junctions ahead, from sunnypilot's downloaded maps
signs.py            stop and give way signs, which aren't in those maps
update_signs.py     downloads them from OpenStreetMap while the car is off
junctionsd.py       the process that looks for junctions while driving. It says what it finds in JUNCTIONS_FILE
slow_down.py        when to slow down, and how much. Runs in plannerd
"""
import json
import math
import time
from dataclasses import asdict
from pathlib import Path

from openpilot.sunnypilot.junctions.roads import Junction

PARAM = "JunctionSlowDown"
SIGNS_FILE = Path("/data/junctions/signs.npz")
JUNCTIONS_FILE = Path("/dev/shm/junctions_ahead.json")
VALID_S = 1.5


def say(junctions: list[Junction], measured: float, path: Path = JUNCTIONS_FILE) -> None:
  """measured: the time.monotonic() of the position"""
  tmp = path.with_suffix(".tmp")
  tmp.write_text(json.dumps({"time": measured, "junctions": [asdict(j) for j in junctions]}))
  tmp.replace(path)


class Listener:
  """For plannerd: never raises, and only reads the file again when there's a new one"""
  def __init__(self, path: Path = JUNCTIONS_FILE):
    self._path = path
    self._last = 0

  def take(self) -> tuple[list[Junction], float] | None:
    """The junctions and how old they are in seconds, None if there's nothing new"""
    try:
      changed = self._path.stat().st_mtime_ns
      if changed == self._last:
        return None
      self._last = changed
      said = json.loads(self._path.read_text())
      age = time.monotonic() - float(said["time"])
      junctions = [Junction(**j) for j in said["junctions"]]
      if not 0. <= age <= VALID_S or not all(math.isfinite(j.distance) for j in junctions):
        return None
      return junctions, age
    except (OSError, ValueError, TypeError, KeyError):
      return None

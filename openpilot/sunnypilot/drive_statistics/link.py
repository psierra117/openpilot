"""For Local Link: what the server's page shows of the statistics, and lines of drives that the device doesn't have anymore"""
from openpilot.common.hardware.hw import Paths
from openpilot.sunnypilot.drive_statistics.recordings import Recordings, add_up, is_line, on_device, unfinished
from openpilot.sunnypilot.local_link import Refused

LOOK_S = 30.  # between two looks at the storage
MAX_LINES = 1000


class Statistics:
  def __init__(self, recordings: Recordings | None = None, root: str | None = None):
    self._recordings, self._root = recordings or Recordings(), root or Paths.log_root()
    self._next_look = -1e9
    self._shown: dict[str, dict] | None = None
    self._waiting: list[str] = []
    self._state: dict = {}
    self._totals: dict = {}

  def state(self, clock: float) -> dict:
    """known: minutes of each recording, None if it is still evaluated here"""
    lines = self._recordings.lines()
    if lines is self._shown and clock < self._next_look:
      return self._state
    self._next_look = clock + LOOK_S
    self._waiting = unfinished(on_device(self._root), self._recordings)
    if lines is not self._shown or not self._state:
      self._totals = add_up(list(lines.values()))
    self._shown = lines
    self._state = {"totals": self._totals, "waiting": len(self._waiting),
                   "known": {**{name: x["minutes"] for name, x in lines.items()}, **dict.fromkeys(self._waiting)}}
    return self._state

  def add(self, lines) -> None:
    """Only what is missing here, or has more minutes. So the same lines again change nothing"""
    if not isinstance(lines, list) or len(lines) > MAX_LINES or not all(is_line(x) for x in lines):
      raise Refused("value")
    known, waiting = self._recordings.lines(), unfinished(on_device(self._root), self._recordings)
    self._recordings.add([x for x in lines if x["name"] not in waiting and x["minutes"] > (known[x["name"]]["minutes"] if x["name"] in known else 0)])

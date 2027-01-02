"""The lines of all recordings. Lines are only appended, so a power loss costs the last one at most, and that one is evaluated again"""
import itertools
import json
import math
import os
import re
from pathlib import Path

from openpilot.sunnypilot.drive_statistics import FOLDER, HANDS, OFF, ON, OVERRIDE
from openpilot.sunnypilot.local_connect.local_uploader import SMALL_LOG, kept_logs

NAME = re.compile(r"[0-9a-f]{8}--[0-9a-f]{10}")
MINUTE = re.compile(rf"({NAME.pattern})--([0-9]{{1,5}})")
PAUSE_S = 2.  # letting go for a moment is not a new override
REPEAT_S = 5.  # the same warning again
SPEED_STEP, SPEED_STEPS, STANDING = 10, 20, 1.  # km/h
SEAM_S = 3.  # a new recording starts when video stops or starts, for example at a secure area
STOP_S = 1.5 * 3600  # a shorter interruption belongs to the drive
DROVE_M = 100.
SAME_CLOCK_S = 2.
MAX_MINUTES = 10_000


def summarize(name: str, minutes: list[dict], modified: float) -> dict:
  """minutes: of one recording, in order. modified: when the log of the first one was written, if nothing else tells the time"""
  offset = dist = standing = 0.
  speed: list[list[float]] = []
  states: list[list] = [[0., OFF]]
  overrides: dict[str, list[float]] = {k: [0, 0.] for k in HANDS}
  released = dict.fromkeys(HANDS, -1e9)
  alerts, last_alert = 0, {}
  for m in minutes:
    speed += [[round(offset + t, 2), v] for t, v in m["speed"]]
    for t, state in m["states"] or [[0., OFF]]:
      if states[-1][1] != state:
        states.append([round(offset + (0. if t < .5 else t), 2), state])
    for t, *alert in m["alerts"]:
      alerts += offset + t - last_alert.get(tuple(alert), -1e9) >= REPEAT_S
      last_alert[tuple(alert)] = offset + t
    for kind, spans in m["hands"].items():
      for begin, end in spans:
        overrides[kind][0] += offset + begin - released[kind] > PAUSE_S
        overrides[kind][1] += end - begin
        released[kind] = offset + end
    dist += m["dist"]
    offset += m["length"]
  if len(states) > 1 and states[1][0] == 0.:
    states.pop(0)

  ends = [s[0] for s in states[1:]] + [offset]
  times = {s: round(sum(e - b for (b, x), e in zip(states, ends, strict=True) if x == s), 1) for s in (OFF, ON, OVERRIDE)}
  meters, speeds, i = [0., 0., 0.], [0.] * SPEED_STEPS, 0
  for a, b in itertools.pairwise(speed):
    seconds = b[0] - a[0]
    if not 0 < seconds < 2:
      continue  # a gap in the log
    while i < len(states) - 1 and states[i + 1][0] <= a[0]:
      i += 1
    meters[states[i][1]] += a[1] / 3.6 * seconds
    if a[1] < STANDING:
      standing += seconds
    else:
      speeds[min(int(a[1] // SPEED_STEP), SPEED_STEPS - 1)] += seconds
  scale = round(dist) / max(sum(meters), 1.)

  gps = next((m["gps"] for m in minutes if m["gps"] is not None), None)
  clocks = [m["clock"] for m in minutes if m["clock"] is not None]
  wall = gps if gps is not None else clocks[-1] if clocks else None
  first, last = minutes[0], minutes[-1]
  return {"name": name, "minutes": len(minutes), "start": round(first["mono"] + wall if wall is not None else modified - first["length"]),
          "timed": gps is not None, "length": round(offset, 1), "dist": round(dist), "engaged_s": times[ON], "override_s": times[OVERRIDE],
          "off_s": times[OFF], "meters": [round(m * scale) for m in meters], "standing": round(standing), "speeds": [round(s) for s in speeds],
          "top": round(max((v for _, v in speed), default=0)), "overrides": {k: [n, round(s, 1)] for k, (n, s) in overrides.items()},
          "disengages": sum(a[1] != OFF and b[1] == OFF for a, b in itertools.pairwise(states)), "alerts": alerts,
          "begin": round(first["mono"], 2), "end": round(last["mono"] + last["length"], 2),
          "gps": round(gps, 2) if gps is not None else None, "clock": round(clocks[0], 2) if clocks else None}


def is_number(value, highest: float = 1e10) -> bool:
  return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) and 0 <= value <= highest


def is_line(line) -> bool:
  """Whether a line from elsewhere is complete and can be added up"""
  if not isinstance(line, dict) or line.keys() != summarize("", [EMPTY], 60.).keys():
    return False
  numbers = ("start", "length", "dist", "engaged_s", "override_s", "off_s", "standing", "top", "disengages", "alerts", "begin", "end")

  def row(values, count: int) -> bool:
    return isinstance(values, list) and len(values) == count and all(is_number(v) for v in values)
  return (isinstance(line["name"], str) and NAME.fullmatch(line["name"]) is not None and isinstance(line["timed"], bool)
          and isinstance(line["minutes"], int) and is_number(line["minutes"], MAX_MINUTES) and line["minutes"] > 0
          and all(is_number(line[k]) for k in numbers) and all(line[k] is None or is_number(line[k]) for k in ("gps", "clock"))
          and row(line["meters"], 3) and row(line["speeds"], SPEED_STEPS)
          and isinstance(line["overrides"], dict) and line["overrides"].keys() == set(HANDS) and all(row(v, 2) for v in line["overrides"].values()))


EMPTY = {"mono": 0., "gps": None, "clock": None, "length": 60., "dist": 0., "speed": [], "states": [], "hands": {}, "alerts": []}


def drives(lines: list[dict]) -> list[list[dict]]:
  """The recordings of each drive. Only what the logs prove is put together: the time since the device was switched on, or GPS time"""
  chains: list[list[dict]] = []
  for line in sorted(lines, key=lambda x: x["name"]):
    before = chains[-1][-1] if chains else None
    if before and int(line["name"][:8], 16) == int(before["name"][:8], 16) + 1 and -.5 <= line["begin"] - before["end"] <= SEAM_S:
      chains[-1].append(line)
    else:
      chains.append([line])

  def first(chain: list[dict], what: str) -> float | None:
    return next((x[what] for x in chain if x[what] is not None), None)

  def interruption(a: list[dict], b: list[dict]) -> float | None:
    end, begin = a[-1]["end"], b[0]["begin"]
    gps_a, gps_b, clock_a, clock_b = first(a, "gps"), first(b, "gps"), first(a[::-1], "clock"), first(b, "clock")
    if gps_a is not None and gps_b is not None:
      return begin + gps_b - end - gps_a
    same = clock_a is not None and clock_b is not None and abs(clock_a - clock_b) < SAME_CLOCK_S  # not switched off in between
    return begin - end if same else None

  out: list[list[dict]] = []
  drove: list[dict] = []  # the last one that wasn't only standing around
  last: list[dict] = []  # its last part, as the times start again when the device was switched off
  for chain in chains:
    if sum(x["dist"] for x in chain) < DROVE_M:
      out.append(chain)
      continue
    gap = interruption(last, chain) if last else None
    if gap is not None and 0 <= gap <= STOP_S:
      drove += chain
    else:
      drove = [*chain]
      out.append(drove)
    last = chain
  return out


def add_up(lines: list[dict]) -> dict:
  """Without the ones where the car only stood around, as on the server's page"""
  drove = [d for d in drives(lines) if sum(x["dist"] for x in d) >= DROVE_M]
  lines = [x for d in drove for x in d]

  def total(key: str) -> float:
    return round(sum(x[key] for x in lines), 1)
  return {"drives": len(drove), "since": min((x["start"] for x in lines if x["timed"]), default=None),
          **{k: total(k) for k in ("length", "dist", "engaged_s", "override_s", "off_s", "standing", "disengages", "alerts")},
          "meters": [sum(x["meters"][i] for x in lines) for i in range(3)], "top": max((x["top"] for x in lines), default=0),
          "overrides": {k: [sum(x["overrides"][k][0] for x in lines), round(sum(x["overrides"][k][1] for x in lines), 1)] for k in HANDS}}


class Recordings:
  def __init__(self, folder: Path = FOLDER):
    self.file = folder / "recordings.jsonl"
    self._stamp: tuple | None = None
    self._lines: dict[str, dict] = {}
    self.tried: dict[str, int] = {}  # how many minutes of a recording were evaluated here, also the unreadable ones

  def lines(self) -> dict[str, dict]:
    """By name. Of a recording that is there more than once, the one with the most minutes counts"""
    try:
      stat = self.file.stat()
      stamp = (stat.st_mtime_ns, stat.st_size)
      if stamp == self._stamp:
        return self._lines
      text = self.file.read_text(errors="replace")
    except OSError:
      if self._stamp is not None:
        self._stamp, self._lines, self.tried = None, {}, {}
      return self._lines
    found: dict[str, dict] = {}
    tried: dict[str, int] = {}
    for row in text.splitlines():
      try:
        line = json.loads(row)
      except ValueError:
        continue  # empty, or cut off
      if isinstance(line, dict) and "tried" in line:
        tried[line.get("name", "")] = line.pop("tried")
      if is_line(line) and line["minutes"] >= found.get(line["name"], line)["minutes"]:
        found[line["name"]] = line
    self._stamp, self._lines, self.tried = stamp, found, tried
    return found

  def add(self, lines: list[dict]) -> None:
    """In one write, because the process and Local Link both do it. It begins with a line break in case the last one was cut off"""
    if not lines:
      return
    self.file.parent.mkdir(parents=True, exist_ok=True)
    data = ("\n" + "".join(json.dumps(x, separators=(",", ":")) + "\n" for x in lines)).encode()
    fd = os.open(self.file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
      if os.write(fd, data) != len(data):
        raise OSError("disk full")
      os.fsync(fd)
    finally:
      os.close(fd)


def on_device(root: str) -> dict[str, dict[int, Path]]:
  """The small logs of each recording, also the ones the uploader keeps of deleted minutes"""
  found: dict[str, dict[int, Path]] = {}
  for folder, file in ((kept_logs(root), ""), (root, SMALL_LOG)):
    try:
      names = os.listdir(folder)
    except OSError:
      continue
    for name in names:
      match, path = MINUTE.fullmatch(name), Path(folder, name, file)
      if match and path.is_file():
        found.setdefault(match[1], {})[int(match[2])] = path
  return found


def unfinished(found: dict[str, dict[int, Path]], recordings: Recordings) -> list[str]:
  """Recordings of which the device has more minutes than were evaluated"""
  lines = recordings.lines()
  return sorted(name for name, minutes in found.items() if len(minutes) > max(recordings.tried.get(name, 0), lines[name]["minutes"] if name in lines else 0))

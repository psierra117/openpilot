"""Reads the small log of one minute. All times are seconds since the first frame of the minute"""
from pathlib import Path

from openpilot.sunnypilot.drive_statistics import HANDS, OFF, ON, OVERRIDE
from openpilot.tools.lib.logreader import LogReader

FPS = 20
TOOK_OVER_S, ROLLING = .5, 1.  # braking counts up to that long after the cruise control went off, and from that speed in m/s
STEP_S = .5  # between two speeds
TOO_FAST_GAP_S = 10.


def word(enum) -> str:
  """The name of a value. A log from another branch may have some that this one doesn't know"""
  try:
    return str(enum)
  except RuntimeError:
    return "unknown"


class Hands:
  """When the driver steers, accelerates or brakes although the system does it: [begin, end] of each time"""
  def __init__(self):
    self.spans: dict[str, list[list[float]]] = {k: [] for k in HANDS}
    self._on: set[str] = set()
    self._cruise_t, self._braking = -1e9, True  # a pedal that is already pressed when the log begins is no new one

  def update(self, t: float, cruise: bool, lateral: bool, steering: bool, gas: bool, braking: bool, v: float) -> None:
    if cruise:
      self._cruise_t = t
    # the brake turns the cruise control off at once, often before the log shows the pedal
    took_over = "brake" in self._on or (not self._braking and v > ROLLING and t - self._cruise_t <= TOOK_OVER_S)
    self._braking = braking
    for kind, on in (("steer", steering and (cruise or lateral)), ("gas", gas and cruise), ("brake", braking and took_over)):
      if on and kind in self._on:
        self.spans[kind][-1][1] = t
      elif on:
        self.spans[kind].append([t, t])
        self._on.add(kind)
      else:
        self._on.discard(kind)


def read_minute(path: Path) -> dict:
  """Empty if there is nothing in it"""
  start = first = last = None
  frames = 0
  wall_gps = wall_clock = None
  cruise = mads = alert = ""
  hands = Hands()
  speed: list[list[float]] = []
  states: list[list] = []
  alerts: list[list] = []
  dist, v_last, too_fast = 0., None, -1e9

  for e in LogReader(str(path), only_union_types=True):
    kind, t = e.which(), e.logMonoTime / 1e9
    first, last = first if first is not None else t, t
    if kind == "qNarrowRoadEncodeIdx":
      if start is None:
        start = e.qNarrowRoadEncodeIdx.timestampSof / 1e9 or t
      frames += 1
    elif kind == "clocks" and wall_clock is None and e.clocks.wallTimeNanos > 1.7e18:
      wall_clock = e.clocks.wallTimeNanos / 1e9 - t
    elif kind in ("gpsLocationExternal", "gpsLocation") and wall_gps is None:
      g = getattr(e, kind)
      if g.hasFix:
        wall_gps = g.unixTimestampMillis / 1e3 - t
    elif kind == "carState":
      c = e.carState
      if v_last is not None:
        dist += c.vEgo * min(t - v_last, 1.)
      v_last = t
      hands.update(t, cruise in ("enabled", "overriding"), mads in ("enabled", "overriding"), c.steeringPressed, c.gasPressed, c.brakePressed, c.vEgo)
      if not speed or t - speed[-1][0] >= STEP_S - .05:
        speed.append([t, round(c.vEgo * 3.6, 1)])
    elif kind == "selfdriveStateSP":
      mads = word(e.selfdriveStateSP.mads.state)
    elif kind == "selfdriveState":
      s = e.selfdriveState
      cruise = word(s.state)
      state = OFF
      if "overriding" in (cruise, mads):
        state = OVERRIDE
      elif cruise in ("enabled", "softDisabling", "preEnabled") or mads in ("enabled", "softDisabling"):
        state = ON
      if not states or states[-1][1] != state:
        states.append([t, state])
      text = ": ".join(x.replace("\n", " ").strip() for x in (s.alertText1, s.alertText2) if x.strip())
      level = word(s.alertStatus)
      if level != "normal" and text and text != alert:
        alerts.append([t, "critical" if level == "critical" else "warning", text])
      alert = text if level != "normal" else ""
    elif kind == "onroadEventsSP":
      if any(word(x.name) == "speedLimitTooFast" for x in e.onroadEventsSP.events):
        if t - too_fast > TOO_FAST_GAP_S:
          alerts.append([t, "warning", "too_fast"])
        too_fast = t
  if first is None or last is None:
    return {}

  begin = start if start is not None else first
  length = frames / FPS if frames else last - begin

  def rel(t: float) -> float:
    return round(min(max(t - begin, 0.), length), 2)
  gps = wall_gps is not None and wall_gps + begin > 1.7e9
  return {"mono": begin, "gps": wall_gps if gps else None, "clock": wall_clock, "length": round(length, 2), "dist": round(dist, 1),
          "speed": [[rel(t), v] for t, v in speed], "states": [[rel(t), s] for t, s in states],
          "hands": {k: [[rel(a), rel(b)] for a, b in spans] for k, spans in hands.spans.items()}, "alerts": [[rel(t), *a] for t, *a in alerts]}

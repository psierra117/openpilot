"""When several pictures of a sign become a sign. Plain Python, no packages.

A sign only counts once it was followed over several pictures, got larger (the car drives towards it) and the pictures agree
on it. In doubt nothing is reported: a missed sign is better than a wrong one.
"""
import math
from dataclasses import dataclass, field

LIMITS = (10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120, 130)
NUMBERS = tuple(str(v) for v in LIMITS)
ENDS = ("end_limit", "end_all")
SPEED = NUMBERS + ENDS
PRIORITY = ("stop", "yield", "priority_road", "priority_crossing")
TOWN = ("town_entry", "town_exit")
AREA = ("play_street", "end_play_street", "bicycle_street", "end_bicycle_street")
OVERTAKING = ("no_overtaking", "end_no_overtaking")
WARNING = ("warning_children", "warning_pedestrians", "warning_cyclists", "warning_roadworks", "warning_traffic_light", "warning_animals",
           "warning_danger", "warning_curve", "warning_bumps", "warning_slippery", "warning_narrow", "warning_ice", "warning_crosswind",
           "warning_descent", "warning_ascent", "warning_crossroads", "warning_aircraft", "warning_congestion", "warning_railway",
           "pedestrian_crossing", "no_entry")
INFO = ("motor_road", "end_motor_road", "motorway", "end_motorway", "minimum_speed", "end_minimum_speed", "advisory_speed", "end_advisory_speed")
# crossed_out: a crossed out or covered speed limit. It has its own class so that it does NOT count as a limit
CLASSES = SPEED + PRIORITY + TOWN + AREA + OVERTAKING + WARNING + INFO + ("crossed_out", "other")
NO_SPEED = PRIORITY + OVERTAKING + WARNING + INFO  # recognized to not mistake them for a limit, nothing else happens
MEANINGLESS = ("crossed_out", "other")

# What the supplementary sign under a speed limit says, several at once are possible.
# length: for the next 3 km, distance: starts in 200 m, reason: road damage, noise ...
SUPPLEMENTARY = ("length", "wet", "time", "days", "trucks", "distance", "arrow", "reason", "other")
UNCONDITIONAL = frozenset(("length", "reason"))
CHARACTERS = " 0123456789,mk-"
TEXT_LENGTH = 5

CENTER_X, HORIZON_Y = 672.0, 380.0  # px, at 1344x760
SIGN_M = 0.75


@dataclass
class Detection:
  """A sign in one picture. x, y: center, s: diameter, all in px at a picture width of 1344."""
  cls: str
  conf: float
  x: float
  y: float
  s: float
  supplementary: tuple | None = None  # () = nothing below the sign, None = not looked at
  length: int = 0  # m on the supplementary sign, 0 = unknown


def shape(cls: str) -> str:
  """Outer shape. Empty: unknown, "other" can be anything, from far away also a real sign."""
  if cls == "other":
    return ""
  if cls.startswith("warning") or cls == "priority_crossing":
    return "triangle"
  if cls in SPEED + OVERTAKING + ("crossed_out",):
    return "round"
  if cls in TOWN:
    return "town"
  return "blue" if cls in INFO + AREA + ("pedestrian_crossing",) else cls


@dataclass
class Track:
  t0: float
  t: float
  x: float
  y: float
  s: float
  s0: float
  s_max: float
  vx: float = 0.0  # px/s
  vy: float = 0.0
  n: int = 0
  votes: dict = field(default_factory=dict)
  best: dict = field(default_factory=dict)  # the surest single picture of each class
  supplementary: dict = field(default_factory=dict)
  supplementary_sum: float = 0.0
  supplementary_n: int = 0
  lengths: list = field(default_factory=list)

  def add(self, d: Detection, t: float) -> None:
    if self.n and t > self.t:
      self.vx, self.vy = (d.x - self.x) / (t - self.t), (d.y - self.y) / (t - self.t)
    self.t, self.x, self.y, self.s = t, d.x, d.y, d.s
    self.s_max = max(self.s_max, d.s)
    self.n += 1
    # large (near) pictures count more than small ones
    self.votes[d.cls] = self.votes.get(d.cls, 0.0) + d.conf * min(d.s, 48.0)
    self.best[d.cls] = max(self.best.get(d.cls, 0.0), d.conf)
    if d.supplementary is not None and d.s >= 20:  # nothing is legible on a smaller one
      self.supplementary_sum += min(d.s, 60.0)
      self.supplementary_n += 1
      for k in d.supplementary:
        self.supplementary[k] = self.supplementary.get(k, 0.0) + min(d.s, 60.0)
    if d.length:
      self.lengths.append(d.length)

  @property
  def side_m(self) -> float:
    """Estimated distance to the side, right is positive"""
    return (self.x - CENTER_X) * SIGN_M / self.s

  @property
  def height_m(self) -> float:
    """Estimated height above the camera. Gantry: above 3, sticker on the car ahead: below 0"""
    return (HORIZON_Y - self.y) * SIGN_M / self.s

  @property
  def left(self) -> bool:
    return self.x < CENTER_X - self.s

  def result(self) -> tuple[str, float]:
    total = sum(self.votes.values())
    # the bar across the sign is often invisible at night and from far away: a quarter of the votes is enough
    if self.votes.get("crossed_out", 0.0) >= 0.25 * total > 0:
      return "crossed_out", self.votes["crossed_out"] / total
    cls, value = max(self.votes.items(), key=lambda kv: kv[1])
    return cls, (value / total if total else 0.0)

  def length(self) -> int:
    """0 rather than a wrong one: 100 m instead of 1000 m would end the limit too early"""
    if len(self.lengths) < 3:
      return 0
    best = max(set(self.lengths), key=self.lengths.count)
    return best if self.lengths.count(best) >= 0.8 * len(self.lengths) else 0

  def share(self, kind: str) -> float:
    return self.supplementary.get(kind, 0.0) / self.supplementary_sum if self.supplementary_sum else 0.0

  def conditions(self) -> tuple[str, ...]:
    """A condition counts even in doubt: it's then shown with the limit"""
    if not self.supplementary_sum:
      return ()
    share = {k: v / self.supplementary_sum for k, v in self.supplementary.items()}
    found = [k for k in SUPPLEMENTARY if share.get(k, 0.0) >= (0.5 if k in UNCONDITIONAL else 0.4)]
    # the pictures disagree about which condition it is: there still is one
    if not set(found) - UNCONDITIONAL and sum(v for k, v in share.items() if k not in UNCONDITIONAL) > 0.5:
      found.append(max((k for k in share if k not in UNCONDITIONAL), key=lambda k: share[k]))
    return tuple(k for k in SUPPLEMENTARY if k in found)


@dataclass
class Sign:
  t: float
  kind: str  # "limit", "end", "unclear" or a class of NO_SPEED
  limit: int  # km/h, 0 if it's no limit
  agreement: float  # share of the votes
  size: float
  reason: str = ""
  supplementary: tuple = ()
  length: int = 0  # m, the supplementary sign's length or distance
  trucks_only: bool = False  # surely
  left: bool = False
  both_sides: bool = False  # the same sign left and right: surely for this road
  other_lane: bool = False  # left and right of ANOTHER lane (exit, side road)
  side_m: float = 0.0
  overhead: bool = False
  mostly: str = ""  # "unclear": what most of the pictures say
  town: bool = False
  second: bool = False  # below another limit at the same place, only valid at times

  @property
  def conditional(self) -> bool:
    return bool(set(self.supplementary) - UNCONDITIONAL)


class Plausibility:
  """Limits go down in steps, 120 - 100 - 80 - 60. A 30 while driving 120 is for another road, or misread"""
  DROP = 60  # km/h in one step. 100 - 50 at a town is normal
  TOO_FAST = 40  # km/h above the limit: slower than that, the car could really be there
  NO_LIMIT = 130
  REMEMBER_M = 2000.

  def __init__(self):
    self.limit = 0  # the last one the camera read
    self.driven = 0.

  def drive(self, step: float) -> None:
    self.driven += step
    if self.driven > self.REMEMBER_M:
      self.limit = 0

  def check(self, sign: Sign, map_limit: int, kph: float) -> bool:
    """Also remembers it, if it's plausible"""
    if sign.other_lane or sign.trucks_only or sign.kind not in ("limit", "end"):
      return True
    before = min(self.limit or map_limit or kph, self.NO_LIMIT)
    if sign.kind == "limit" and before - sign.limit >= self.DROP and kph - sign.limit > self.TOO_FAST:
      return False
    if not sign.second:
      self.limit, self.driven = sign.limit, 0.
    return True


class Roadworks:
  """From a roadworks sign with a limit behind it to the end of its limits, although most of them don't show the symbol.
  Only for the display and the log, it doesn't change which limit counts."""
  SIGN = "warning_roadworks"
  LIMIT_WITHIN_M = 1000.  # after the roadworks sign
  SAME_PLACE_M = 60.  # the limit on the same post can be reported first
  NO_LIMIT_M = 5000.  # the end was missed
  REMEMBER_M = 2000.  # the limit before the roadworks
  TURN = math.radians(45.)

  def __init__(self):
    self.active = False
    self._since_sign = math.inf  # m, inf = there was none
    self._before = 0  # km/h, the limit before the roadworks. 0: there was none
    self._last: tuple[int, int] = (0, 0)  # the last limit and the one before it
    self._driven = math.inf  # m since the last limit
    self._turned = 0.  # rad since the last limit or roadworks sign
    self._road = self._sign_road = ""

  def _end(self) -> None:
    self.active, self._since_sign, self._before = False, math.inf, 0

  def drive(self, step: float, turned: float, road: str) -> str:
    """Every picture. Returns what to log"""
    self._since_sign += step
    self._driven += step
    self._turned += turned
    self._road = road or self._road
    waiting = self._since_sign < math.inf
    if abs(self._turned) > self.TURN and self._road != self._sign_road and (self.active or waiting):
      was = self.active
      self._end()
      return "roadworks ended: another road" if was else ""
    if self.active and self._driven > self.NO_LIMIT_M:
      self._end()
      return f"roadworks ended: no limit for {self.NO_LIMIT_M / 1e3:.0f} km"
    if not self.active and self._since_sign > self.LIMIT_WITHIN_M:
      self._since_sign = math.inf
    return ""

  def see(self, sign: Sign, map_limit: int, plausible: bool = True) -> str:
    """A sign the car just passed. Returns what to log"""
    if sign.kind == self.SIGN:
      found = f"roadworks sign, {sign.size:.0f}px, {sign.agreement:.0%}"
      self._turned, self._sign_road = 0., self._road
      if self.active:
        return found
      limit, before = self._last if self._driven < self.SAME_PLACE_M else (0, self._last[0] if self._driven < self.REMEMBER_M else 0)
      self._since_sign, self._before = 0., max(before, map_limit)
      started = self._start(limit) if limit else ""
      return f"{found} | {started}" if started else found
    if sign.other_lane or sign.conditional or sign.trucks_only or not plausible or sign.kind not in ("limit", "end"):
      return ""

    if sign.kind == "end":
      was, self._last = self.active, (0, 0)
      self._end()
      return "roadworks ended: end sign" if was else ""
    self._last, self._driven = (sign.limit, self._last[0]), 0.
    self._turned, self._sign_road = 0., self._road
    if self.active:
      if self._before and sign.limit >= self._before:
        self._end()
        return f"roadworks ended: {sign.limit} as before"
      return ""
    return self._start(sign.limit) if self._since_sign <= self.LIMIT_WITHIN_M else ""

  def _start(self, limit: int) -> str:
    if self._before and limit >= self._before:
      return f"roadworks not started: {limit}, before {self._before}"
    self.active = True
    return f"roadworks started: {limit}, before {self._before or '-'}"


class SignTracker:
  MIN_SEEN = 3
  MIN_AGREEMENT = 0.70
  MIN_CONF = 0.95  # the number has to be read this surely in at least one picture
  MIN_AGREEMENT_TOWN = 0.85  # signposts and yellow advertising look similar
  MIN_SIZE = 22.0  # px
  MIN_GROWTH = 1.25  # stickers on the truck ahead don't grow
  MIN_RATE = 0.15  # or it grows quickly: behind a bend it only shows up when it's near
  MAX_DURATION = 9.0  # s, visible for longer: moves with the car
  GONE_AFTER = 0.7  # s
  SAME_PLACE = 1.0  # s
  SIDE_ROAD = 4.0  # s, a priority road sign this near: stop and yield are for the side road
  STANDSTILL = 1.5  # m/s, nothing is decided below
  OVERHEAD_M = 2.8
  STICKER_M, STICKER_RATE = -0.3, 0.35  # lower than the camera and growing slowly
  LANE_M = 3.0
  TRUCKS_SURE, TRUCKS_SEEN = 0.8, 3  # leaving a limit out as "trucks only" needs more than showing a condition

  def __init__(self):
    self.tracks: list[Track] = []
    self.waiting: list[Sign] = []
    self.priority_t = -1e9

  def _match(self, tr: Track, d: Detection, t: float) -> float | None:
    dt = max(t - tr.t, 0.0)
    if dt > self.GONE_AFTER:
      return None
    # In curves the whole picture moves by several hundred px per second. From the second picture on the movement is known
    x, y = tr.x + tr.vx * dt, tr.y + tr.vy * dt
    reach = max(tr.s, d.s) * 1.5 + (900.0 if tr.n == 1 and d.cls in tr.votes else 300.0) * dt
    dist = min(((x - d.x) ** 2 + (y - d.y) ** 2) ** 0.5, ((tr.x - d.x) ** 2 + (tr.y - d.y) ** 2) ** 0.5)
    if dist > reach or not 0.6 <= d.s / tr.s <= 2.6:
      return None
    # a triangle doesn't become a diamond: that's the next sign
    main = max(tr.votes, key=lambda k: tr.votes[k])
    old, new, large = shape(main), shape(d.cls), max(tr.s, d.s)
    if old == new:
      return dist
    if old and new:
      sure = d.conf >= 0.6 and tr.votes[main] >= 0.6 * sum(tr.votes.values())
      return None if sure and dist > 0.4 * min(tr.s, d.s) else dist + large
    return dist if dist <= 0.7 * large + 80.0 * dt else None

  def update(self, detections: list[Detection], t: float, v: float | None = None) -> list[Sign]:
    """The detections of one picture taken at t (s), v in m/s -> signs the car just passed"""
    pairs = sorted((dist, i, j) for i, tr in enumerate(self.tracks) for j, d in enumerate(detections)
                   if (dist := self._match(tr, d, t)) is not None)
    used_tracks, used = set(), set()
    for _, i, j in pairs:
      if i not in used_tracks and j not in used:
        self.tracks[i].add(detections[j], t)
        used_tracks.add(i)
        used.add(j)
    for j, d in enumerate(detections):
      if j not in used:
        tr = Track(t, t, d.x, d.y, d.s, d.s, d.s)
        tr.add(d, t)
        self.tracks.append(tr)

    for tr in self.tracks:
      if tr.t == t and tr.n >= self.MIN_SEEN:
        cls, agreement = tr.result()
        if cls in ("priority_road", "priority_crossing") and agreement >= self.MIN_AGREEMENT:
          self.priority_t = t

    visible = []
    for tr in self.tracks:
      if t - tr.t < self.GONE_AFTER:
        visible.append(tr)
      elif (sign := self._finish(tr, v)) is not None:
        self.waiting.append(sign)
    self.tracks = visible
    return self._release(t)

  def _approaching(self, tr: Track) -> bool:
    growth = tr.s_max / tr.s0
    return growth >= self.MIN_GROWTH or (growth >= 1.12 and math.log(growth) / max(tr.t - tr.t0, 0.2) >= self.MIN_RATE)

  def _finish(self, tr: Track, v: float | None) -> Sign | None:
    cls, agreement = tr.result()
    slow = cls in PRIORITY + WARNING  # at crossroads the car drives slowly, and stands at a stop sign
    if cls in MEANINGLESS or tr.n < self.MIN_SEEN or tr.s_max < self.MIN_SIZE or not self._approaching(tr):
      return None
    if cls in SPEED and tr.height_m < self.STICKER_M and math.log(tr.s_max / tr.s0) / max(tr.t - tr.t0, 0.2) < self.STICKER_RATE:
      return None
    if tr.t - tr.t0 > (60.0 if slow else self.MAX_DURATION) or (v is not None and v < self.STANDSTILL and not slow):
      return None

    sign = Sign(tr.t, "unclear", 0, agreement, tr.s_max, left=tr.left, side_m=tr.side_m, overhead=tr.height_m > self.OVERHEAD_M, mostly=cls)
    if agreement < (self.MIN_AGREEMENT_TOWN if cls in TOWN + AREA else self.MIN_AGREEMENT):
      sign.reason = "pictures disagree"
      return sign
    if cls in NUMBERS and tr.best[cls] < self.MIN_CONF:
      sign.reason = "number never read surely"
      return sign
    if cls in NO_SPEED:
      return Sign(tr.t, cls, 0, agreement, tr.s_max)
    if cls in TOWN:
      # Entering a town sets no limit: signposts were read as town signs too often. The map knows the limit there
      return Sign(tr.t, "limit" if cls == "town_entry" else "end", 0, agreement, tr.s_max, cls, town=True)
    if cls in AREA:
      limit = {"play_street": 10, "bicycle_street": 30}.get(cls, 0)
      return Sign(tr.t, "limit" if limit else "end", limit, agreement, tr.s_max, cls)

    sign.mostly = ""
    sign.kind, sign.limit = ("end", 0) if cls in ENDS else ("limit", int(cls))
    sign.supplementary = tr.conditions()
    sign.length = tr.length() if {"length", "distance"} & set(sign.supplementary) else 0
    sign.trucks_only = tr.supplementary_n >= self.TRUCKS_SEEN and tr.share("trucks") >= self.TRUCKS_SURE
    return sign

  def _resolve(self, group: list[Sign], supporting: list[Sign], t: float) -> Sign:
    """Signs at the same place: the same -> one, different -> unclear"""
    def different() -> bool:
      return len({(s.kind, s.limit, s.town) for s in group}) > 1

    if different() and all(s.overhead for s in group):  # gantry: one for each lane, ours is above us
      group = [s for s in group if abs(s.side_m) < 2.0] or group
    if different():  # the same left and right of us, another one for the exit
      sides: dict = {}
      for s in group:
        sides.setdefault((s.kind, s.limit), set()).add(s.left)
      twice = [k for k, side in sides.items() if len(side) == 2]
      if len(twice) == 1:
        group = [s for s in group if (s.kind, s.limit) == twice[0]]
    if different():
      names = ", ".join(sorted({str(s.limit or s.kind) for s in group}))
      return Sign(t, "unclear", 0, 0.0, max(s.size for s in group), f"different signs: {names}")

    sign = max(group, key=lambda s: s.agreement)
    sign.both_sides = len({s.left for s in group}) == 2 or any(u.left != sign.left and u.mostly == str(sign.limit) for u in supporting)
    beside = [s.side_m for s in group if not s.overhead]
    sign.other_lane = (not sign.both_sides and len(beside) == len(group) > 1 and min(beside) * max(beside) > 0
                       and max(beside) - min(beside) >= self.LANE_M)
    return sign

  def _release(self, t: float) -> list[Sign]:
    done = []
    while self.waiting:
      first = min(self.waiting, key=lambda s: s.t)
      if t - first.t < self.GONE_AFTER + self.SAME_PLACE:
        break
      if first.kind in NO_SPEED:
        self.waiting.remove(first)
        if not (first.kind in ("stop", "yield") and abs(first.t - self.priority_t) <= self.SIDE_ROAD):
          done.append(first)
        continue
      group = [s for s in self.waiting if s.t - first.t <= self.SAME_PLACE and s.kind not in NO_SPEED]
      self.waiting = [s for s in self.waiting if s not in group]
      # left surely 120, right mostly 120: the second one doesn't contradict, it supports the first
      sure = {str(s.limit) for s in group if s.kind == "limit" and s.limit}
      supporting = [s for s in group if s.kind == "unclear" and s.mostly in sure]
      group = [s for s in group if s not in supporting]
      group = [s for s in group if not s.town] or group  # a limit at the town sign is more specific
      # always valid (100) and only at times (80 when wet): both, one after the other
      always = [s for s in group if not s.conditional]
      at_times = [s for s in group if s.conditional]
      sign = self._resolve(always or at_times, supporting, first.t)
      if not (sign.town and sign.kind == "limit"):
        done.append(sign)
      at_times = [s for s in at_times if not s.trucks_only and s.kind == "limit" and s.limit != sign.limit]
      if always and at_times and sign.kind == "limit":
        second = self._resolve(at_times, [], first.t)
        if second.kind == "limit":
          second.second = True
          done.append(second)
    return done

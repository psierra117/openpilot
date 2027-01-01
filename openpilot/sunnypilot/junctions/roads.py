"""The road network from sunnypilot's downloaded maps (© OpenStreetMap contributors, ODbL), and the junctions ahead of the car.

The maps have the ways with all their points, names, numbers and one-way streets, but neither the kind of road nor signs. Where
ways share a point they meet. The road ahead is followed along its number, its name, or straight on. The signs come
from signs.py.
"""
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import capnp

from openpilot.common.hardware.hw import Paths

EARTH_M_PER_DEG = 111_195.
TILE_DEG, GROUP_DEG = 0.25, 2
CELL_DEG = 0.002  # of the index
LOADED_M, MOVED_M = 2500., 1200.  # the roads this close are loaded, again after the car moved this far

MAX_OFF_M = 20.  # from the middle of the road
MAX_ANGLE = 40.  # deg, between the car and the road
ANGLE_WEIGHT = 0.3  # m per deg
OTHER_ROAD_M = 6.  # another road than the one followed has to be this much closer
LOOK_AHEAD_M = 350.

ON = 45.  # deg, up to this a road goes on
SIDE = (40., 150.)  # deg, a road to the side
MERGE = 30.  # deg, a road that gives way and joins a one-way road at less than this: a slip road, not a junction
RING_M = (30., 300.)  # around a roundabout
RING_CORNER = 65.  # deg, more is a corner: one-way streets around a block, or the middle of a large junction
SIGN_M = 40.  # a sign is at most this far before its junction

Point = tuple[float, float]
Key = tuple[int, int]
Signs = dict[Key, tuple[str, str]]  # what stands at a point of a way ("stop", "give_way" or "traffic_signals"), and its direction tag


def point_key(point: Point) -> Key:
  """OpenStreetMap has 7 decimals, the floats in the maps differ after that"""
  return round(point[0] * 1e7), round(point[1] * 1e7)


class Way:
  __slots__ = ("name", "one_way", "points", "ref")

  def __init__(self, name: str, ref: str, one_way: bool, points: list[Point]):
    self.name, self.ref, self.one_way, self.points = name, ref, one_way, points


@dataclass(frozen=True)
class Position:
  way: int
  segment: int  # between this point and the next one
  forward: bool  # along the points
  t: float  # 0 to 1 on the segment, along the points


@dataclass(frozen=True)
class Junction:
  point: Point
  distance: float  # m
  ends: bool = False  # the road ends here: it meets another one
  left: bool = False  # a road to this side
  right: bool = False
  sign: str = ""  # "stop" or "give_way" for this car
  roundabout: bool = False


def offset(a: Point, b: Point) -> tuple[float, float]:
  """m to the north and east"""
  return (b[0] - a[0]) * EARTH_M_PER_DEG, (b[1] - a[1]) * EARTH_M_PER_DEG * math.cos(math.radians(a[0]))


def meters(a: Point, b: Point) -> float:
  return math.hypot(*offset(a, b))


def heading(a: Point, b: Point) -> float:
  north, east = offset(a, b)
  return math.degrees(math.atan2(east, north))


def turn(a: float, b: float) -> float:
  """From heading a to b, -180 to 180, positive to the right"""
  return (b - a + 180.) % 360. - 180.


def tile_path(root: Path, lat: float, lon: float) -> Path:
  south, west = math.floor(lat / TILE_DEG) * TILE_DEG, math.floor(lon / TILE_DEG) * TILE_DEG
  group = Path(str(math.floor(south / GROUP_DEG) * GROUP_DEG)) / str(math.floor(west / GROUP_DEG) * GROUP_DEG)
  return root / "offline" / group / f"{south:.6f}_{west:.6f}_{south + TILE_DEG:.6f}_{west + TILE_DEG:.6f}"


def load_ways(root: Path, lat: float, lon: float) -> list[Way]:
  """All ways around a position"""
  schema = capnp.load(str(Path(__file__).with_name("offline.capnp")))
  d = LOADED_M / EARTH_M_PER_DEG
  e = d / max(0.1, math.cos(math.radians(lat)))
  ways = []
  for path in sorted({tile_path(root, lat + i * d, lon + j * e) for i in (-1, 1) for j in (-1, 1)}):
    if not path.is_file():
      continue
    tile = schema.Offline.from_bytes_packed(path.read_bytes(), traversal_limit_in_words=2 ** 62)
    ways += [Way(w.name, w.ref, w.oneWay, [(n.latitude, n.longitude) for n in w.nodes]) for w in tile.ways
             if w.minLat < lat + d and w.maxLat > lat - d and w.minLon < lon + e and w.maxLon > lon - e and len(w.nodes) > 1]
  return ways


class Roads:
  def __init__(self, ways: list[Way], signs: Signs | None = None):
    self._signs = signs or {}
    self.ways: list[Way] = []
    self._at: defaultdict[Point, list[tuple[int, int]]] = defaultdict(list)  # the ways at a point, and where it is in them
    self._cells: defaultdict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
    seen = set()
    for way in ways:
      key = (way.points[0], way.points[-1], len(way.points), way.points[len(way.points) // 2])
      if key in seen:  # tiles overlap
        continue
      seen.add(key)
      index = len(self.ways)
      self.ways.append(way)
      cells = [(math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG)) for lat, lon in way.points]
      for i, point in enumerate(way.points):
        self._at[point].append((index, i))
        if i:
          (y0, x0), (y1, x1) = cells[i - 1], cells[i]
          for y in range(min(y0, y1), max(y0, y1) + 1):
            for x in range(min(x0, x1), max(x0, x1) + 1):
              self._cells[y, x].append((index, i - 1))

  def locate(self, here: Point, bearing: float, followed: set[int] | None = None) -> Position | None:
    """followed: the ways the car was expected on"""
    y, x = math.floor(here[0] / CELL_DEG), math.floor(here[1] / CELL_DEG)
    best, best_cost = None, math.inf
    for way_index, i in {s for dy in (-1, 0, 1) for dx in (-1, 0, 1) for s in self._cells.get((y + dy, x + dx), ())}:
      way = self.ways[way_index]
      a, b = way.points[i], way.points[i + 1]
      (py, px), (sy, sx) = offset(a, here), offset(a, b)
      length = sy * sy + sx * sx
      if length == 0.:
        continue
      t = min(max((py * sy + px * sx) / length, 0.), 1.)
      off = math.hypot(py - t * sy, px - t * sx)
      if off > MAX_OFF_M:
        continue
      angle = abs(turn(bearing, heading(a, b)))
      forward = angle <= 90.
      angle = angle if forward else 180. - angle
      if angle > MAX_ANGLE or (way.one_way and not forward):
        continue
      cost = off + ANGLE_WEIGHT * angle + (0. if followed is None or way_index in followed else OTHER_ROAD_M)
      if cost < best_cost:
        best, best_cost = Position(way_index, i, forward, t), cost
    return best

  def _branches(self, point: Point, way: int, index: int, step: int) -> list[tuple[int, int, int]]:
    """The other roads at a point: the way, where the point is in it, and the direction away from it"""
    found = []
    for w, i in self._at[point]:
      for s in (1, -1):
        if 0 <= i + s < len(self.ways[w].points) and not (w == way and i == index and s == -step):
          found.append((w, i, s))
    return found

  def _heading_from(self, way: int, index: int, step: int, distance: float = 15.) -> float:
    """Of a road away from a point. Not only its first meters, they often bend"""
    points = self.ways[way].points
    start, i, gone = points[index], index, 0.
    while 0 <= i + step < len(points) and gone < distance:
      gone += meters(points[i], points[i + step])
      i += step
    return heading(start, points[i])

  def ahead(self, position: Position, look_ahead: float = LOOK_AHEAD_M) -> tuple[list[Junction], set[int]]:
    """The junctions on the way ahead up to the one where the road ends, and the ways followed"""
    way_index, step = position.way, 1 if position.forward else -1
    points = self.ways[way_index].points
    index = position.segment + (1 if position.forward else 0)
    distance = meters(points[position.segment], points[position.segment + 1]) * (1. - position.t if position.forward else position.t)
    junctions: list[Junction] = []
    followed = {way_index}
    last_junction = -math.inf  # m
    sign, sign_at, signals_at = "", -math.inf, -math.inf
    while distance <= look_ahead:
      way = self.ways[way_index]
      point = way.points[index]
      branches = self._branches(point, way_index, index, step)
      kind, direction = self._signs.get(point_key(point), ("", ""))
      if kind == "traffic_signals":
        signals_at = distance
      elif kind and len(branches) < 2 and direction != ("backward" if step == 1 else "forward"):
        if direction in ("forward", "backward", "both") or self._to_junction(way_index, index, step) <= \
           min(distance - last_junction, self._to_junction(way_index, index, -step)):
          sign, sign_at = kind, distance
      enterable = [b for b in branches if b[2] == 1 or not self.ways[b[0]].one_way]
      if not enterable:
        break  # a dead end, or the end of the map
      going_on = enterable[0]
      if len(branches) > 1:
        arriving = turn(180., self._heading_from(way_index, index, -step))
        turns = {b: turn(arriving, self._heading_from(*b)) for b in enterable}
        going_on = min(enterable, key=lambda b: abs(turns[b]) - 360. * self._same_road(way, b[0]))
        ends = abs(turns[going_on]) > ON and not self._same_road(way, going_on[0])
        sides = [turns[b] for b in enterable if b != going_on or ends]
        in_ring = way.one_way and self._is_ring((way_index, index - step, step))
        merges = self.ways[going_on[0]].one_way and abs(turns[going_on]) < MERGE
        signed = distance - sign_at <= SIGN_M and distance - signals_at > SIGN_M and kind != "traffic_signals" and not merges
        junctions.append(Junction(point, distance, ends, any(-SIDE[1] <= t <= -SIDE[0] for t in sides),
                                  any(SIDE[0] <= t <= SIDE[1] for t in sides), sign if signed else "",
                                  not in_ring and self._is_ring(going_on)))
        sign, sign_at, last_junction = "", -math.inf, distance
        if ends:
          break
      way_index, index, step = going_on
      followed.add(way_index)
      points = self.ways[way_index].points
      distance += max(0.01, meters(points[index], points[index + step]))
      index += step
    return junctions, followed

  def _is_ring(self, branch: tuple[int, int, int]) -> bool:
    """One-way and back at the same point after a short round without a corner"""
    way, index, step = branch
    if step != 1 or not self.ways[way].one_way:
      return False
    start = self.ways[way].points[index]
    first = arriving = None
    gone = 0.
    while gone <= RING_M[1]:
      points = self.ways[way].points
      gone += meters(points[index], points[index + 1])
      direction = heading(points[index], points[index + 1])
      if arriving is None or first is None:
        first = direction
      elif abs(turn(arriving, direction)) > RING_CORNER:
        return False
      arriving, index = direction, index + 1
      if points[index] == start:
        return gone >= RING_M[0] and abs(turn(arriving, first)) <= RING_CORNER
      if index + 1 == len(points):  # a ring in several pieces: straight on
        going_on = [(w, i) for w, i, s in self._branches(points[index], way, index, 1) if s == 1 and self.ways[w].one_way]
        if not going_on:
          return False
        way, index = min(going_on, key=lambda b: abs(turn(arriving, heading(*self.ways[b[0]].points[b[1]:b[1] + 2]))))
    return False

  def _to_junction(self, way: int, index: int, step: int) -> float:
    """m to the next junction on this way, inf if it's far. For signs without a direction: they belong to the nearer one"""
    points, gone = self.ways[way].points, 0.
    while 0 <= index + step < len(points) and gone <= SIGN_M:
      gone += meters(points[index], points[index + step])
      index += step
      if len(self._branches(points[index], way, index, step)) > 1:
        return gone
    return math.inf

  def _same_road(self, way: Way, other_index: int) -> bool:
    other = self.ways[other_index]
    return bool(way.ref and way.ref == other.ref) or bool(not way.ref and not other.ref and way.name and way.name == other.name)


class RoadMap:
  """Loads the roads around the car when it needs them"""
  def __init__(self, root: Path | None = None, signs=None):
    self._root = Path(root if root is not None else Paths.mapd_root())
    self._signs = signs  # a SignMap
    self._loaded_at: Point | None = None
    self._roads = Roads([])
    self._followed: set[int] | None = None

  def ahead(self, lat: float, lon: float, bearing: float) -> list[Junction] | None:
    """None: the car isn't on a known road"""
    here = lat, lon
    if self._loaded_at is None or meters(self._loaded_at, here) > MOVED_M:
      signs = self._signs.around(lat, lon, LOADED_M) if self._signs is not None else {}
      self._roads, self._loaded_at, self._followed = Roads(load_ways(self._root, lat, lon), signs), here, None
    position = self._roads.locate(here, bearing, self._followed)
    if position is None:
      self._followed = None
      return None
    junctions, self._followed = self._roads.ahead(position)
    return junctions

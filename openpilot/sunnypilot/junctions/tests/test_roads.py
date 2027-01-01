import math

import capnp
import pytest

from openpilot.sunnypilot.junctions import roads as module
from openpilot.sunnypilot.junctions.roads import EARTH_M_PER_DEG, RoadMap, Roads, Way, point_key, tile_path
from openpilot.sunnypilot.junctions.signs import SignMap

LAT, LON = 10.1, 20.1


def at(north, east):
  return LAT + north / EARTH_M_PER_DEG, LON + east / EARTH_M_PER_DEG / math.cos(math.radians(LAT))


def way(*points, name="", ref="", one_way=False):
  return Way(name, ref, one_way, [at(*p) for p in points])


def look(ways, here=(0, 0), bearing=0., signs=None):
  roads = Roads(ways, {point_key(at(*p)): s for p, s in (signs or {}).items()})
  position = roads.locate(at(*here), bearing)
  assert position is not None
  return roads.ahead(position)[0]


CROSS = way((200, -300), (200, 0), (200, 300), ref="R 2")
ROAD = way((-50, 0), (100, 0), (200, 0), ref="R 1")
ON = way((200, 0), (300, 0), (500, 0), ref="R 1")


def ring(radius=15, pieces=1, reverse=False):
  center = 200 + radius
  points = [(center - radius * math.cos(a * math.pi / 8), radius * math.sin(a * math.pi / 8)) for a in range(17)]
  points[16] = points[0]
  points = points[::-1] if reverse else points
  n = 16 // pieces
  return [way(*points[i * n:(i + 1) * n + 1], one_way=True) for i in range(pieces)]


def test_the_road_ends():
  junction, = look([ROAD, CROSS])
  assert junction.ends and junction.left and junction.right and not junction.sign and junction.distance == pytest.approx(200, abs=1)


@pytest.mark.parametrize("bearing", [0., 30., -30.])
def test_the_road_goes_on(bearing):
  junction, = look([ROAD, ON, CROSS], bearing=bearing)
  assert not junction.ends and junction.left and junction.right


def test_a_bend_is_no_junction():
  assert look([ROAD, way((200, 0), (200, 300))]) == []


def test_a_numbered_road_that_turns_goes_on():
  first = look([ROAD, way((200, 0), (200, 300), ref="R 1"), way((200, 0), (200, -300))])[0]
  assert not first.ends and first.left and not first.right


def test_one_way_streets_are_not_entered():
  junction, = look([ROAD, way((200, -300), (200, 0), one_way=True), way((200, 0), (200, 300), one_way=True)])
  assert junction.ends and junction.right and not junction.left


def test_the_wrong_way():
  roads = Roads([way((0, 0), (200, 0), one_way=True)])
  assert roads.locate(at(50, 0), 180.) is None and roads.locate(at(50, 0), 0.) is not None
  assert roads.locate(at(50, 40), 0.) is None


@pytest.mark.parametrize("direction, there", [("forward", True), ("both", True), ("", True), ("backward", False)])
def test_signs(direction, there):
  ways = [way((-50, 0), (100, 0), (185, 0), (200, 0), ref="R 1"), ON, CROSS]
  assert (look(ways, signs={(185, 0): ("stop", direction)})[0].sign == "stop") == there


def test_a_sign_without_a_direction_behind_the_junction():
  ways = [ROAD, way((200, 0), (210, 0), (300, 0), (600, 0), ref="R 1"), CROSS, way((300, 0), (300, 100))]
  assert [j.sign for j in look(ways, signs={(210, 0): ("give_way", "")})] == ["", ""]
  assert look(ways, here=(290, 0), bearing=180., signs={(210, 0): ("give_way", "")})[-1].sign == "give_way"
  ways = [ROAD, way((200, 0), (210, 0), (235, 0), (600, 0), ref="R 1"), CROSS, way((235, 0), (235, 100))]
  for north in (190, 202):  # also when that junction is just behind the car
    assert not any(j.sign for j in look(ways, here=(north, 0), signs={(210, 0): ("give_way", "")}))


def test_a_sign_with_traffic_lights():
  ways = [way((-50, 0), (185, 0), (190, 0), (200, 0), ref="R 1"), ON, CROSS]
  assert not look(ways, signs={(185, 0): ("give_way", "forward"), (190, 0): ("traffic_signals", "")})[0].sign


def test_a_slip_road():
  main = way((0, 60), (200, 0), (400, -60), one_way=True, ref="R 5")
  slip = way((-50, 0), (185, 0), (200, 0), one_way=True)
  assert not look([slip, main], signs={(185, 0): ("give_way", "forward")})[0].sign


@pytest.mark.parametrize("pieces", [1, 2, 4])
@pytest.mark.parametrize("reverse", [False, True])
def test_a_roundabout(pieces, reverse):
  first, *others = look([ROAD, *ring(pieces=pieces, reverse=reverse), way((230, 0), (500, 0), ref="R 1")])
  assert first.roundabout and not any(j.roundabout for j in others)


def test_no_roundabout():
  corners = [(200, 0), (200, 20), (220, 20), (220, 0), (200, 0)]
  assert not look([ROAD, way(*corners, one_way=True), ON])[0].roundabout  # the middle of a large junction
  assert not look([ROAD, *ring(radius=100), ON])[0].roundabout


def test_it_ends_with_the_map():
  assert look([ROAD]) == []


def test_loops_end():
  a = way((0, 0), (0.1, 0), (0, 0.1), (0, 0), ref="R 1")
  assert isinstance(look([a, way((0, 0), (0, 50), ref="R 1")], here=(0, 1), bearing=90.), list)


def test_from_a_map_file(tmp_path):
  schema = capnp.load(str(module.Path(module.__file__).with_name("offline.capnp")))
  tile = schema.Offline.new_message()
  ways = [way((-50, 0), (100, 0), (185, 0), (200, 0), ref="R 1"), CROSS]
  for w, out in zip(ways, tile.init("ways", len(ways)), strict=True):
    lats, lons = zip(*w.points, strict=True)
    out.ref, out.minLat, out.maxLat, out.minLon, out.maxLon = w.ref, min(lats), max(lats), min(lons), max(lons)
    for p, node in zip(w.points, out.init("nodes", len(w.points)), strict=True):
      node.latitude, node.longitude = p
  path = tile_path(tmp_path, LAT, LON)
  assert path == tmp_path / "offline/10/20/10.000000_20.000000_10.250000_20.250000"
  path.parent.mkdir(parents=True)
  path.write_bytes(tile.to_bytes_packed())
  lat, lon = at(185, 0)
  signs = SignMap.from_elements([{"id": 1, "lat": round(lat, 7), "lon": round(lon, 7), "tags": {"highway": "stop", "direction": "forward"}}], (10, 20, 11, 21))
  junction, = RoadMap(tmp_path, signs).ahead(LAT, LON, 0.) or []
  assert junction.ends and junction.sign == "stop"
  assert RoadMap(tmp_path / "nothing").ahead(LAT, LON, 0.) is None


def test_tiles_west_and_south():
  assert tile_path(module.Path("/m"), -10.1, -20.1) == module.Path("/m/offline/-12/-22/-10.250000_-20.250000_-10.000000_-20.000000")

import numpy as np

EARTH_M_PER_DEG = 111_195.
NEARBY_DEG = 0.5
MOVED_DEG = 0.1
FAR_M = 20_000.  # nothing nearby is at least this far away, up to 65° north


class Areas:
  """Polygons, and the box (south, west, north, east) in which all of them are known"""
  def __init__(self, points: np.ndarray, starts: np.ndarray, box: np.ndarray, region: str = ""):
    # points: (n, 2) lat, lon of all polygons one after the other, starts: the first point of each
    self.box = box
    self.region = region  # the countries it was downloaded for, only to show it
    end = np.append(starts[1:], len(points)).astype(int)
    following = np.arange(1, len(points) + 1)
    following[end - 1] = starts
    self.points, self.following = points, points[following]
    self.starts, self.lengths = starts.astype(int), end - starts.astype(int)
    self.low, self.high = np.minimum.reduceat(points, self.starts), np.maximum.reduceat(points, self.starts)
    self._center: np.ndarray | None = None

  @classmethod
  def load(cls, path) -> "Areas":
    with np.load(path, allow_pickle=False) as f:
      areas = cls(f["points"].astype(np.float64), f["starts"], f["box"].astype(np.float64),
                  str(f["region"]) if "region" in f else "")
    if len(areas.starts) == 0 or areas.box.shape != (4,):
      raise ValueError("no areas in the file")
    return areas

  def _load_nearby(self, here: np.ndarray) -> None:
    """All of them would take the comma four too long"""
    near = ((self.low < here + NEARBY_DEG) & (self.high > here - NEARBY_DEG)).all(1)
    points = np.repeat(near, self.lengths)
    self.a, self.b = self.points[points], self.following[points]
    self.a_starts = np.append(0, np.cumsum(self.lengths[near])[:-1]).astype(int)
    self._center = here

  def clearance(self, lat: float, lon: float) -> float:
    """m to the nearest area or to the end of the map, at most FAR_M. 0 inside an area or off the map"""
    scale = np.array([EARTH_M_PER_DEG, EARTH_M_PER_DEG * np.cos(np.radians(lat))])
    here = np.array([lat, lon])
    south, west, north, east = self.box
    edge = min((lat - south) * scale[0], (north - lat) * scale[0], (lon - west) * scale[1], (east - lon) * scale[1])
    if not edge > 0.:  # also NaN
      return 0.

    if self._center is None or np.abs(here - self._center).max() > MOVED_DEG:
      self._load_nearby(here)
    edge = min(edge, FAR_M)
    if len(self.a) == 0:
      return edge

    a, b = (self.a - here) * scale, (self.b - here) * scale
    crosses = (a[:, 0] > 0.) != (b[:, 0] > 0.)
    dy = np.where(crosses, b[:, 0] - a[:, 0], 1.)
    crosses &= a[:, 1] - a[:, 0] * (b[:, 1] - a[:, 1]) / dy > 0.
    if np.any(np.add.reduceat(crosses.astype(int), self.a_starts) % 2):
      return 0.

    d = b - a
    t = np.clip(-(a * d).sum(1) / np.maximum((d * d).sum(1), 1e-9), 0., 1.)
    nearest = a + d * t[:, None]
    return min(edge, float(np.sqrt((nearest * nearest).sum(1).min())))

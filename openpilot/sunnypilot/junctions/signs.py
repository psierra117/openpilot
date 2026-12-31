"""Stop signs, give way signs and traffic lights from OpenStreetMap (© OpenStreetMap contributors, ODbL), as points of the ways"""
import math
import os
from pathlib import Path

import numpy as np

from openpilot.sunnypilot.junctions.roads import EARTH_M_PER_DEG, Signs

KINDS = ("stop", "give_way", "traffic_signals")
DIRECTIONS = ("", "forward", "backward", "both")
QUERY = f'node["highway"~"^({"|".join(KINDS)})$"]'


class SignMap:
  def __init__(self, points: np.ndarray, kinds: np.ndarray, directions: np.ndarray, box: np.ndarray):
    # points: (n, 2) lat, lon in 1e-7 deg
    self.points, self.kinds, self.directions, self.box = points, kinds, directions, box
    if not len(points) == len(kinds) == len(directions) or points.shape[1:] != (2,) or box.shape != (4,):
      raise ValueError("not a sign file")

  @classmethod
  def from_elements(cls, elements: list[dict], box) -> "SignMap":
    nodes = {e["id"]: e for e in elements}.values()  # the tiles share their borders
    points = np.array([(round(e["lat"] * 1e7), round(e["lon"] * 1e7)) for e in nodes], dtype=np.int32).reshape(-1, 2)
    kinds = np.array([KINDS.index(e["tags"]["highway"]) for e in nodes], dtype=np.uint8)
    directions = [e["tags"].get("direction", "") for e in nodes]
    return cls(points, kinds, np.array([DIRECTIONS.index(d) if d in DIRECTIONS else 0 for d in directions], dtype=np.uint8), np.array(box))

  @classmethod
  def load(cls, path: Path) -> "SignMap":
    with np.load(path, allow_pickle=False) as f:
      return cls(f["points"], f["kinds"], f["directions"], f["box"])

  def save(self, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "wb") as f:
      np.savez_compressed(f, points=self.points, kinds=self.kinds, directions=self.directions, box=self.box)
      f.flush()
      os.fsync(f.fileno())
    self.load(tmp)  # raises if it can't be used
    tmp.replace(path)

  def around(self, lat: float, lon: float, distance: float) -> Signs:
    d = distance / EARTH_M_PER_DEG * 1e7
    e = d / max(0.1, math.cos(math.radians(lat)))
    near = (np.abs(self.points[:, 0] - lat * 1e7) < d) & (np.abs(self.points[:, 1] - lon * 1e7) < e)
    return {(int(p[0]), int(p[1])): (KINDS[k], DIRECTIONS[s])
            for p, k, s in zip(self.points[near], self.kinds[near], self.directions[near], strict=True)}

#!/usr/bin/env python3
"""
Makes the area file from OpenStreetMap (© OpenStreetMap contributors, ODbL). The device does it itself (update_areas.py). By hand:
  python openpilot/sunnypilot/secure_areas/build_areas.py areas.npz --box 45.7 5.8 55.2 17.3
Outside the box no video is recorded, it has to contain every place you drive to. The default is Germany, Austria and Switzerland.
"""
import argparse
import json
import math
import time
import urllib.parse
import urllib.request
from http.client import HTTPException

import numpy as np

URL = "https://overpass-api.de/api/interpreter"
MILITARY = "^(barracks|base|airfield|naval_base|range|training_area|ammunition|depot|storage|office)$"
FILTERS = ('["landuse"="military"]', f'["military"~"{MILITARY}"]', '["aeroway"="aerodrome"]')
TILE = 3.5  # degrees
DEFAULT_BOX = (45.7, 5.8, 55.2, 17.3)
RETRY_S = (10, 30, 60, 120)


def wanted(tags: dict) -> bool:
  return not any(tags.get(k, "no") != "no" for k in ("abandoned", "disused", "razed", "demolished")) and tags.get("military") != "abandoned"


def rings(element: dict) -> list[list[tuple[float, float]]]:
  """The outlines. Holes are left out: the area counts as a whole"""
  if element["type"] == "way":
    parts = [element.get("geometry", [])]
  else:
    parts = [m["geometry"] for m in element.get("members", []) if m["type"] == "way" and m.get("role") != "inner" and m.get("geometry")]
  lines = [[(p["lat"], p["lon"]) for p in part if p] for part in parts]
  lines = [line for line in lines if len(line) > 1]
  done = []
  while lines:
    ring = lines.pop()
    while ring[0] != ring[-1]:
      ends = [(math.dist(ring[a], line[b]), a, b, i) for i, line in enumerate(lines) for a in (0, -1) for b in (0, -1) if line[0] != line[-1]]
      gap, a, b, i = min(ends, default=(math.inf, 0, 0, 0))
      if gap >= math.dist(ring[0], ring[-1]):
        break  # a piece is missing in the map: closed with a straight line
      line = lines.pop(i)
      if a == 0:
        ring.reverse()
      ring += (line if b == 0 else line[::-1])[gap == 0.:]
    done.append(ring[:-1] if ring[0] == ring[-1] else ring)
  return [ring for ring in done if len(ring) > 2]


def fetch(box, say) -> list[dict]:
  area = "({},{},{},{})".format(*box)
  return ask("[out:json][timeout:120];(" + "".join(f"way{f}{area};relation{f}{area};" for f in FILTERS) + ");out geom;", say)


def ask(query: str, say) -> list[dict]:
  for wait in (*RETRY_S, None):
    try:
      request = urllib.request.Request(URL, urllib.parse.urlencode({"data": query}).encode(), {"User-Agent": "osm-area-export"})
      with urllib.request.urlopen(request, timeout=150) as response:
        answer = json.load(response)
      if "remark" in answer:  # it ran out of time or memory: incomplete
        raise OSError(answer["remark"])
      if not answer.get("osm3s", {}).get("timestamp_osm_base"):
        raise OSError("no data on the server")
      return answer["elements"]
    except (OSError, ValueError, HTTPException) as e:
      if wait is None:
        raise OSError(f"OpenStreetMap doesn't answer: {e}") from e
      say(f"  again: {e}")
      time.sleep(wait)
  raise AssertionError


def tiles(box, size: float = TILE) -> list[list[float]]:
  south, west, north, east = box
  return [[round(float(x), 4) for x in (lat, lon, min(lat + size, north), min(lon + size, east))]
          for lat in np.arange(south, north, size) for lon in np.arange(west, east, size)]


def build(box, say=lambda text: None) -> tuple[np.ndarray, np.ndarray, list[str]]:
  """The points and starts for the area file, and the elements without an outline. Raises OSError if OpenStreetMap doesn't answer"""
  outlines, lost, seen = [], [], set()
  for tile in tiles(box):
    elements = fetch(tile, say)
    for e in elements:
      key = (e["type"], e["id"])
      if key in seen or not wanted(e.get("tags", {})):
        continue
      seen.add(key)
      found = rings(e)
      outlines += found
      if not found:
        lost.append(f"{e['type']}/{e['id']} {e.get('tags', {}).get('name', '')}")
    say(f"{tile}: {len(elements)}, together {len(seen)}")
  starts = np.cumsum([0] + [len(r) for r in outlines[:-1]])
  return np.array([p for r in outlines for p in r]), starts, lost


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("output")
  parser.add_argument("--box", nargs=4, type=float, default=DEFAULT_BOX, metavar=("SOUTH", "WEST", "NORTH", "EAST"))
  args = parser.parse_args()
  points, starts, lost = build(args.box, print)
  print(f"without an outline, left out: {len(lost)}", *lost, sep="\n  ")
  np.savez_compressed(args.output, points=points, starts=starts, box=np.array(args.box))
  print(f"{len(starts)} areas written to {args.output}")


if __name__ == "__main__":
  main()

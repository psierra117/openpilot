#!/usr/bin/env python3
"""
Makes the area file from OpenStreetMap (© OpenStreetMap contributors, ODbL). Run it on a computer:
  python openpilot/sunnypilot/secure_areas/build_areas.py areas.npz --box 45.7 5.8 55.2 17.3
Outside the box no video is recorded, it has to contain every place you drive to. The default is Germany, Austria and Switzerland.
"""
import argparse
import json
import math
import time
import urllib.parse
import urllib.request

import numpy as np

URL = "https://overpass-api.de/api/interpreter"
MILITARY = "^(barracks|base|airfield|naval_base|range|training_area|ammunition|depot|storage|office)$"
FILTERS = ('["landuse"="military"]', f'["military"~"{MILITARY}"]', '["aeroway"="aerodrome"]')
TILE = 3.5  # degrees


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


def fetch(box) -> list[dict]:
  area = "({},{},{},{})".format(*box)
  query = "[out:json][timeout:120];(" + "".join(f"way{f}{area};relation{f}{area};" for f in FILTERS) + ");out geom;"
  for attempt in range(4):
    try:
      request = urllib.request.Request(URL, urllib.parse.urlencode({"data": query}).encode(), {"User-Agent": "osm-area-export"})
      with urllib.request.urlopen(request, timeout=150) as response:
        answer = json.load(response)
      if "remark" in answer:  # it ran out of time or memory: incomplete
        raise OSError(answer["remark"])
      return answer["elements"]
    except OSError as e:
      print(f"  again: {e}")
      time.sleep(5 * (attempt + 1))
  raise SystemExit("OpenStreetMap doesn't answer, nothing was written")


def main() -> None:
  parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("output")
  parser.add_argument("--box", nargs=4, type=float, default=(45.7, 5.8, 55.2, 17.3), metavar=("SOUTH", "WEST", "NORTH", "EAST"))
  args = parser.parse_args()
  south, west, north, east = args.box
  elements = {}
  for lat in np.arange(south, north, TILE):
    for lon in np.arange(west, east, TILE):
      tile = [round(float(x), 4) for x in (lat, lon, min(lat + TILE, north), min(lon + TILE, east))]
      found = fetch(tile)
      elements.update({(e["type"], e["id"]): e for e in found if wanted(e.get("tags", {}))})
      print(f"{tile}: {len(found)}, together {len(elements)}")
  outlines, lost = [], []
  for e in elements.values():
    found = rings(e)
    outlines += found
    if not found:
      lost.append(f"{e['type']}/{e['id']} {e['tags'].get('name', '')}")
  print(f"without an outline, left out: {len(lost)}", *lost, sep="\n  ")
  starts = np.cumsum([0] + [len(r) for r in outlines[:-1]])
  np.savez_compressed(args.output, points=np.array([p for r in outlines for p in r]), starts=starts, box=np.array(args.box))
  print(f"{len(outlines)} areas written to {args.output}")


if __name__ == "__main__":
  main()

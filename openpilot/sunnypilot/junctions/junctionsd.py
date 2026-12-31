#!/usr/bin/env python3
"""Looks for junctions ahead of the car. Without a good position it says nothing, and plannerd goes on by the driven distance"""
import math
import time

from openpilot.cereal import messaging
from openpilot.common.gps import get_gps_location_service
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.junctions import SIGNS_FILE, say
from openpilot.sunnypilot.junctions.roads import RoadMap
from openpilot.sunnypilot.junctions.signs import SignMap

HZ = 5.
MIN_SPEED = 1.5  # m/s, below that GPS doesn't know the direction
MAX_INACCURACY_M = 20.
MAX_AGE_S = 1.
RETRY_S = 10.


def usable(gps) -> bool:
  # as in gps_fuser: some receivers report no horizontal accuracy
  accuracy = gps.horizontalAccuracy if gps.horizontalAccuracy > 0. else math.sqrt(3) * gps.verticalAccuracy
  return bool(gps.hasFix and 0. < accuracy <= MAX_INACCURACY_M and gps.speed > MIN_SPEED and
              all(map(math.isfinite, (gps.latitude, gps.longitude, gps.bearingDeg))))


def main() -> None:
  try:
    signs = SignMap.load(SIGNS_FILE)
    cloudlog.info(f"junctions: {len(signs.points)} signs")
  except Exception as e:  # not downloaded yet
    signs = None
    cloudlog.warning(f"junctions: no signs: {type(e).__name__}")
  roads = RoadMap(signs=signs)
  params = Params()
  gps_service = get_gps_location_service(params)
  sm = messaging.SubMaster([gps_service])
  while True:
    time.sleep(1 / HZ)
    sm.update(0)
    measured = sm.logMonoTime[gps_service] / 1e9
    gps = sm[gps_service]
    if not sm.updated[gps_service] or time.monotonic() - measured > MAX_AGE_S or not usable(gps):
      continue
    try:
      junctions = roads.ahead(gps.latitude, gps.longitude, gps.bearingDeg)
    except Exception:  # for example a broken map file
      cloudlog.exception("junctions: can't use the maps")
      time.sleep(RETRY_S)
      continue
    if junctions is not None:
      say(junctions, measured)


if __name__ == "__main__":
  main()

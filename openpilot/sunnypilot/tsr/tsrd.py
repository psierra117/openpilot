#!/usr/bin/env python3
"""Traffic Sign Recognition while driving: camera -> networks on the GPU -> signs, as JSON in SERVICE.

Runs with the lowest priority on the small cores and gives up after a few errors. Speed Limit Assist then works with the map
as without it, and there's no alert: selfdrived ignores this process.
"""
import json
import os
import time
from collections import deque

import numpy as np

from openpilot.cereal import messaging
from openpilot.cereal.visionipc import VisionStreamType
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.tsr import SERVICE, get_mode
from openpilot.sunnypilot.tsr.rules import NO_SPEED, Plausibility, Roadworks, Sign, SignTracker
from openpilot.sunnypilot.tsr.sign_log import SignLog
from openpilot.sunnypilot.tsr.vision import HEIGHT, WIDTH, Frame, read_signs

HZ = 5.
MAX_ERRORS = 3
VIDEO = "qNarrowRoadEncodeData"  # segment and frame of the recorded video. The "EncodeIdx" services are only in the log, never sent
SUBSCRIBED = ["carState", "controlsState", "liveMapDataSP", "longitudinalPlanSP", VIDEO]
SEND_S = 15.  # a sign stays in the message this long, the receivers tell them apart by the id
REACTION_TIMEOUT_S = 600.
UNREADABLE_LENGTH_M = 300  # "for the next ? m" below a low limit
LOW_LIMIT = 30


def to_message(sign: Sign, sign_id: int, plausible: bool = True) -> dict:
  extra = set(sign.supplementary)
  length, distance = 0, 0
  if "distance" in extra:
    distance = sign.length or -1  # -1: it doesn't start here, where is unknown
  elif "length" in extra:
    length = sign.length or (UNREADABLE_LENGTH_M if sign.limit <= LOW_LIMIT else 0)
  return {"id": sign_id, "kind": sign.kind, "limit": sign.limit, "t": round(sign.t, 2), "agreement": round(sign.agreement, 2), "second": sign.second,
          "time": bool(extra & {"time", "days"}), "wet": "wet" in extra, "uncertain": bool(extra & {"trucks", "arrow", "other"}),
          "length": length, "has_length": "length" in extra, "distance": distance, "implausible": not plausible,
          "left": sign.left, "both_sides": sign.both_sides, "other_lane": sign.other_lane,
          "overhead": sign.overhead}


def log_extras(sign: Sign) -> list[str]:
  names = {"time": "time_restricted", "days": "time_restricted", "wet": "wet_only", "trucks": "trucks_only" if sign.trucks_only else "trucks_uncertain",
           "arrow": "uncertain", "other": "uncertain"}
  extras = list(dict.fromkeys(names[k] for k in sign.supplementary if k in names))
  for kind in ("length", "distance"):
    if kind in sign.supplementary:
      extras.append(f"{kind}_{sign.length or 'unknown'}{'m' if sign.length else ''}")
  extras += [name for name, value in (("second_sign", sign.second), ("other_lane", sign.other_lane)) if value]
  if sign.mostly == Roadworks.SIGN:
    extras.append("roadworks_sign")  # not recognized surely
  return extras + [f"{sign.size:.0f}px", f"{sign.agreement:.0%}"] + ([sign.reason] if sign.reason else [])


class Places:
  """Where in the recorded video each picture is. A sign is reported about two seconds after it was last seen"""
  def __init__(self):
    self.recent: deque[tuple[float, str]] = deque(maxlen=int(20 * HZ))

  def add(self, t: float, route: str, segment: int, frame: int) -> None:
    self.recent.append((t, f"{route}--{segment}, {frame}"))

  def add_without_video(self, t: float) -> None:
    self.recent.append((t, "no video"))

  def at(self, t: float) -> str:
    return min(self.recent, key=lambda place: abs(place[0] - t))[1]


class Reporter:
  """Collects the signs for the message, and logs each one with what Speed Limit Assist and the driver did with it"""
  def __init__(self, log: SignLog):
    self.log = log
    self.recent: list[dict] = []
    self.open: dict[int, tuple] = {}  # waiting for the reaction
    self.closed: dict[int, tuple] = {}
    self.logged: set[tuple[int, str]] = set()
    self.last_id = 0

  def add(self, sign: Sign, now: float, where: str, map_limit: int, set_speed: int, plausible: bool = True) -> None:
    if sign.kind in NO_SPEED:
      return
    entry = (where, str(sign.limit) if sign.limit else sign.kind, map_limit, set_speed, log_extras(sign) + ([] if plausible else ["implausible"]), now)
    if sign.kind == "unclear":
      self._write(entry, "ignored")
      return
    if sign.trucks_only:
      self._write(entry, "ignored")
      return
    self.last_id = max(self.last_id + 1, int(now * 1e3))  # also increases when the process starts again
    self.recent.append(to_message(sign, self.last_id, plausible))
    if sign.kind == "limit":
      self.open[self.last_id] = entry
    else:
      self._write(entry, "limit_ended")

  def _write(self, entry: tuple, reaction: str) -> None:
    where, camera, map_limit, set_speed, extras, _ = entry
    if reaction == "shown" and "implausible" in extras:
      reaction = "not_shown"
    self.log.sign(where, camera, map_limit, set_speed, reaction, extras)

  def react(self, reactions: list[tuple[int, str]], now: float) -> None:
    for sign_id, reaction in reactions:
      entry = self.open.pop(sign_id, None) or self.closed.get(sign_id)
      if entry is None or (sign_id, reaction) in self.logged:
        continue
      self.logged.add((sign_id, reaction))
      self.closed[sign_id] = entry
      self._write(entry, reaction)
    for sign_id in [k for k, entry in self.open.items() if now - entry[-1] > REACTION_TIMEOUT_S]:
      self._write(self.open.pop(sign_id), "no_reaction")

  def message(self, now: float, ms: float, roadworks: bool = False) -> bytes:
    self.recent = [s for s in self.recent if now - s["id"] / 1e3 < SEND_S]
    return json.dumps({"v": 1, "ms": round(ms), "roadworks": roadworks, "signs": self.recent}).encode()

  def close(self) -> None:
    for entry in self.open.values():
      self._write(entry, "no_reaction")
    self.open = {}


def recognize(params: Params, log: SignLog) -> None:
  from msgq.visionipc import VisionIpcClient
  from openpilot.sunnypilot.tsr.networks import Networks, setup_tinygrad

  start = time.monotonic()
  setup_tinygrad()
  networks = Networks()
  tracker, plausibility, roadworks, reporter, places = SignTracker(), Plausibility(), Roadworks(), Reporter(log), Places()
  pm = messaging.PubMaster([SERVICE])
  sm = messaging.SubMaster(SUBSCRIBED)
  camera = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_NARROW_ROAD, True)  # only the newest picture
  route = ""
  log.message(f"TSR started, {get_mode(params).name}, networks loaded in {time.monotonic() - start:.1f} s")

  ms, next_t, last_t, pictures, slow = 0., 0., 0., 0, 0
  try:
    while True:
      if not camera.is_connected() and not camera.connect(False):
        time.sleep(0.5)
        continue
      time.sleep(max(0., next_t - time.monotonic()))
      buf = camera.recv(timeout_ms=200)
      if buf is None:
        continue
      t = time.monotonic()
      if (buf.width, buf.height) != (WIDTH, HEIGHT):
        raise RuntimeError(f"the camera has {buf.width}x{buf.height} instead of {WIDTH}x{HEIGHT} px, only the comma four is supported")
      sm.update(0)
      if sm.alive[VIDEO]:
        if pictures % HZ == 0 or not route:
          route = params.get("CurrentRoute") or ""  # loggerd can write it a moment after the first picture
        idx = sm[VIDEO].idx
        places.add(t, route or "-", idx.segmentNum, idx.segmentId)
      else:  # paused at a military site or an airport. A new route starts afterwards
        route = ""
        places.add_without_video(t)

      frame = Frame(buf.data, buf.stride, buf.uv_offset)
      frame.detector_input(networks.host["detector"])
      detections = read_signs(frame, networks.run("detector")[0], networks.threshold, networks.run)

      v = sm["carState"].vEgo if sm.seen["carState"] else None
      map_data = sm["liveMapDataSP"]
      map_limit = round(map_data.speedLimit * CV.MS_TO_KPH) if sm.alive["liveMapDataSP"] and sm.valid["liveMapDataSP"] and map_data.speedLimitValid else 0
      set_speed = round(min(sm["carState"].vCruiseCluster, 255.))
      step = (v or 0.) * min(t - last_t, 1.)
      last_t = t
      plausibility.drive(step)
      if event := roadworks.drive(step, sm["controlsState"].curvature * step, map_data.roadName if sm.alive["liveMapDataSP"] else ""):
        log.message(f"{places.at(t)} | {event}")
      for sign in tracker.update(detections, t, v):
        plausible = plausibility.check(sign, map_limit, (v or 0.) * CV.MS_TO_KPH)
        reporter.add(sign, t, places.at(sign.t), map_limit, 0 if set_speed == 255 else set_speed, plausible)
        if event := roadworks.see(sign, map_limit, plausible):
          log.message(f"{places.at(sign.t)} | {event}")
      reporter.react([(r.id, r.reaction) for r in sm["longitudinalPlanSP"].speedLimit.camera.reactions], t)

      msg = messaging.new_message(None, valid=True)
      setattr(msg, SERVICE, reporter.message(t, ms, roadworks.active))
      pm.send(SERVICE, msg)

      took = time.monotonic() - t
      ms = 1e3 * took if not ms else 0.9 * ms + 100. * took
      pictures, slow = pictures + 1, slow + (took > 1. / HZ)
      if pictures in (100, 1500) or pictures % 9000 == 0:
        log.message(f"{ms:.0f} ms per picture, {slow} of {pictures} took longer than {1e3 / HZ:.0f} ms")
      next_t = t + max(1. / HZ, took)
  finally:
    reporter.close()


def main() -> None:
  os.nice(15)
  try:
    os.sched_setaffinity(0, {0, 1, 2, 3})  # the small cores, the large ones are for driving
  except OSError:
    pass
  np.seterr(all="ignore")
  params, log = Params(), SignLog()
  for _ in range(MAX_ERRORS):
    try:
      recognize(params, log)
    except Exception as e:
      cloudlog.exception("tsr: error")
      log.message(f"error: {type(e).__name__}: {e}")
    time.sleep(5.)
  log.message("TSR disabled until the next start")
  while True:  # the manager expects it to keep running
    time.sleep(60.)


if __name__ == "__main__":
  main()

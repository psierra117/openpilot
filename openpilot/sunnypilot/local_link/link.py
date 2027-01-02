#!/usr/bin/env python3
"""
Tells the local connect server about the device and does what somebody pressed on its page. Only runs while the car is off, with
local connect chosen and Local Link turned on (process_config.py).

Like the uploader it only talks in the home Wi-Fi and only to the paired server, and it never pairs by itself. Each part of the state
is only sent again when it has changed or the server asks for it.
"""
import importlib.util
import json
import os
import time
from collections.abc import Callable

from openpilot.cereal import log, messaging
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.common.version import get_version
from openpilot.sunnypilot.drive_statistics.link import Statistics
from openpilot.sunnypilot.local_connect import PAIRING_PARAM
from openpilot.sunnypilot.local_connect.client import Client, ServerError, WrongServer, directly_connected, parse_address
from openpilot.sunnypilot.local_link import Refused, backup
from openpilot.sunnypilot.local_link.maps import Maps
from openpilot.sunnypilot.local_link.settings import Settings

NetworkType = log.DeviceState.NetworkType

POLL_S = 5.
MIN_POLL_S = 0.5  # while somebody has the page open
AWAY_S = 15.  # not at home, or no answer
OLD_SERVER_S = 300.  # it doesn't know local link
CAPABILITIES_S = 30.
MAX_ORDERS = 10
TSR = "openpilot.sunnypilot.tsr.link"  # only in the branch with Traffic Sign Recognition


def find_tsr(params: Params):
  try:
    if importlib.util.find_spec(TSR) is None:
      return None
  except ModuleNotFoundError:
    return None
  return importlib.import_module(TSR).TsrLink(params)


def free_bytes(path: str = "/data") -> int | None:
  try:
    stat = os.statvfs(path)
    return stat.f_bavail * stat.f_frsize
  except OSError:
    return None


class Link:
  def __init__(self, params: Params, mem_params: Params, make_client=Client, routes_file: str = "/proc/net/route", make_tsr=find_tsr, maps: Maps | None = None,
               statistics: Statistics | None = None):
    self._params, self._make_client, self._routes_file = params, make_client, routes_file
    self._settings = Settings(params)
    self._maps = maps or Maps(params, mem_params)
    self._statistics = statistics or Statistics()
    self._tsr = make_tsr(params)
    self._client: Client | None = None
    self._pairing: dict | None = None
    self._sent: dict[str, str] = {}
    self._answers: list[dict] = []
    self._next_capabilities = 0.
    self._about = {"version": get_version(), "branch": params.get("GitBranch") or "", "commit": (params.get("GitCommit") or "")[:9],
                   "tsr": self._tsr is not None, "stats": True}

  def close(self) -> None:
    if self._client is not None:
      self._client.close()
      self._client = None
    self._sent.clear()  # another server, or it was restarted

  def _at_home(self, host: str) -> bool:
    try:
      with open(self._routes_file) as f:
        return directly_connected(host, f.read())
    except (OSError, ValueError):
      return False

  def _parts(self, clock: float) -> dict:
    self._settings.local.refresh(capabilities=clock >= self._next_capabilities)
    if clock >= self._next_capabilities:
      self._next_capabilities = clock + CAPABILITIES_S
    self._maps.ask_server(clock)
    parts: dict[str, Callable] = {"settings": self._settings.page,
                                  "backup": lambda: backup.make(self._params, self._settings), "maps": lambda: self._maps.state(clock),
                                  "stats": lambda: self._statistics.state(clock)}
    if self._tsr is not None:
      parts["tsr"] = self._tsr.state
    return {name: make() for name, make in parts.items()}

  def _do(self, order: dict) -> dict:
    """Checks everything again, whatever the page has checked"""
    what = order.get("do")
    if not self._params.get_bool("IsOffroad"):
      raise Refused("driving")
    if what == "set":
      self._settings.set(order.get("key"), order.get("value"))
    elif what == "restore":
      return backup.restore(self._params, self._settings, order.get("values"), order.get("expected"))
    elif what == "reload":
      self._maps.reload(order.get("what"))
    elif what == "stats":
      self._statistics.add(order.get("lines"))
    elif what == "network" and self._tsr is not None and self._client is not None:
      self._tsr.install(self._client, order.get("network"), order.get("files"))
    else:
      raise Refused("unknown")
    return {}

  def _obey(self, order) -> None:
    if not isinstance(order, dict) or not isinstance(order.get("id"), str):
      return
    try:
      answer = {"ok": True, **self._do(order)}
    except Refused as e:
      answer = {"ok": False, "error": str(e)}
    except (ServerError, WrongServer, OSError) as e:
      cloudlog.info(f"local link: {type(e).__name__}")
      answer = {"ok": False, "error": "transfer"}
    except Exception:
      cloudlog.exception("local link: order failed")
      answer = {"ok": False, "error": "failed"}
    self._answers.append({"id": order["id"], **answer})

  def _talk(self, device: dict, clock: float) -> float:
    assert self._client is not None
    parts = self._parts(clock)
    texts = {name: json.dumps(part, sort_keys=True) for name, part in parts.items()}
    message = {"about": {**self._about, **device}, "answers": self._answers, **{n: p for n, p in parts.items() if texts[n] != self._sent.get(n)}}
    answer = self._client.link(message)
    self._answers = []
    self._sent = texts
    for name in answer.get("want") or []:
      self._sent.pop(name, None)
    orders = answer.get("orders") or []
    for order in orders[:MAX_ORDERS]:
      self._obey(order)
    wait = answer.get("wait")
    if orders or answer.get("want"):
      return 0.
    return min(max(float(wait), MIN_POLL_S), POLL_S) if isinstance(wait, int | float) else POLL_S

  def step(self, online: bool, device: dict, clock: float) -> float:
    """clock: seconds that never jump. Returns how long to wait"""
    pairing = self._params.get(PAIRING_PARAM)
    parsed = parse_address(pairing["address"]) if pairing else None
    if pairing is None or parsed is None or not online or not self._at_home(parsed[0]):
      self.close()
      return AWAY_S / 3
    if pairing != self._pairing:
      self.close()
      self._pairing, self._answers = pairing, []
    try:
      if self._client is None:
        self._client = self._make_client(pairing)
      return self._talk(device, clock)
    except ServerError as e:
      self.close()
      if e.status == 404:
        cloudlog.info("local link: the server needs an update")
        return OLD_SERVER_S
      cloudlog.error(f"local link: server answered {e.status}")
    except (OSError, WrongServer) as e:  # not reachable, or another device with its address
      self.close()
      cloudlog.info(f"local link: {type(e).__name__}")
    except Exception:
      self.close()
      cloudlog.exception("local link: failed")
    return AWAY_S


def describe(sm: messaging.SubMaster) -> dict:
  out: dict = {"free": free_bytes()}
  if sm.seen["deviceState"]:
    out["temp"] = round(float(sm["deviceState"].maxTempC))
  if sm.seen["peripheralState"] and sm["peripheralState"].voltage > 0:
    out["volt"] = round(sm["peripheralState"].voltage / 1000, 1)  # mV on the wire
  return out


def main() -> None:
  params = Params()
  link = Link(params, Params("/dev/shm/params"))
  sm = messaging.SubMaster(["deviceState", "peripheralState"])
  while True:
    sm.update(0)
    state = sm["deviceState"]
    online = sm.alive["deviceState"] and state.networkType in (NetworkType.wifi, NetworkType.ethernet) and not state.networkMetered
    time.sleep(max(link.step(online, describe(sm), time.monotonic()), 0.05))


if __name__ == "__main__":
  main()

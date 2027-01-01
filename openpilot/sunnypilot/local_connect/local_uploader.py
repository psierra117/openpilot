#!/usr/bin/env python3
"""
Sends the drives to the local connect server. Only runs while the car is off and local connect is chosen (process_config.py).

Nothing is sent before all of this is true: Wi-Fi that isn't metered, the server's address is in that network, and the server
has the certificate from the pairing. So not in the car's hotspot, and not in a foreign network that uses the same addresses.

Minutes with a bookmark and the ones around them go first, then the oldest drive, because the deleter removes that one first when
the storage is full. Of each drive first the logs,
then the small video, then the large ones. A file counts as sent once the server has checked it.
"""
import os
import time
from collections.abc import Iterator

from openpilot.cereal import log
import openpilot.cereal.messaging as messaging
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.local_connect import ADDRESS_PARAM, PAIRING_PARAM, SHARED_FOLDERS, STATUS_PARAM
from openpilot.sunnypilot.local_connect.client import Client, ServerError, WrongServer, directly_connected, new_pairing, pairing_code, parse_address
from openpilot.system.loggerd.deleter import PRESERVE_ATTR_NAME, PRESERVE_ATTR_VALUE
from openpilot.system.loggerd.uploader import listdir_by_creation
from openpilot.system.loggerd.xattr_cache import getxattr, setxattr

NetworkType = log.DeviceState.NetworkType

SENT_ATTR = "user.local_connect.sent"  # the size it had
BOOKMARKED_ATTR = "user.local_connect.bookmarked"  # the server knows about it
KEEP_BEFORE, KEEP_AFTER = 2, 1  # minutes, as on the server
SETTLED_S = 60.  # not written to for so long
STALE_LOCK_S = 300.  # a segment takes a minute, so this lock is left over from a power loss
POLL_S = 5.
IDLE_S = 30.
REFUSED, FULL = 403, 507


def rank(name: str) -> int:
  return 2 if name.endswith("camera.hevc") else 1 if name == "qcamera.ts" else 0


def count(files: list) -> str:
  return f"{len(files)} file{'' if len(files) == 1 else 's'}"


def bookmarks(root: str) -> list[str]:
  """Segments with a bookmark, set by loggerd"""
  found = []
  for folder in listdir_by_creation(root):
    try:
      if folder not in SHARED_FOLDERS and getxattr(os.path.join(root, folder), PRESERVE_ATTR_NAME) == PRESERVE_ATTR_VALUE:
        found.append(folder)
    except OSError:  # deleted meanwhile
      pass
  return found


def around(folder: str) -> set[str]:
  drive, _, minute = folder.rpartition("--")
  if not minute.isdecimal():
    return {folder}
  return {f"{drive}--{m}" for m in range(int(minute) - KEEP_BEFORE, int(minute) + KEEP_AFTER + 1)}


def unsent(root: str, now: float) -> Iterator[tuple[str, str, str]]:
  """(folder, name, path), in the order they are sent"""
  folders = listdir_by_creation(root)
  first = {f for bookmark in bookmarks(root) for f in around(bookmark)}
  for folder in sorted(folders, key=lambda f: (f in SHARED_FOLDERS, f not in first)):  # keeps the order otherwise
    try:
      files = {f.name: f.stat() for f in os.scandir(os.path.join(root, folder)) if f.is_file(follow_symlinks=False)}
    except OSError:  # deleted meanwhile
      continue
    if any(name.endswith(".lock") and now - stat.st_mtime < STALE_LOCK_S for name, stat in files.items()):
      continue
    for name in sorted(files, key=lambda n: (rank(n), n)):
      if name.endswith(".lock") or now - files[name].st_mtime < SETTLED_S:
        continue
      path = os.path.join(root, folder, name)
      try:
        if getxattr(path, SENT_ATTR) == str(files[name].st_size).encode():
          continue
      except OSError:
        continue
      yield folder, name, path


def clear_stale_locks(root: str, now: float) -> None:
  """comma's uploader does this, but it doesn't run now. The deleter never removes a folder with a lock"""
  for folder in listdir_by_creation(root):
    try:
      for file in os.scandir(os.path.join(root, folder)):
        if file.name.endswith(".lock") and now - file.stat().st_mtime > STALE_LOCK_S:
          os.unlink(file.path)
    except OSError:
      cloudlog.exception("local connect: clearing locks failed")


class LocalUploader:
  def __init__(self, params: Params, root: str, make_client=Client, make_pairing=new_pairing, routes_file: str = "/proc/net/route"):
    self._params, self._root, self._routes_file = params, root, routes_file
    self._make_client, self._make_pairing = make_client, make_pairing
    self._client: Client | None = None
    self._pairing: dict | None = None
    self._shown: str | None = None
    self._skipped: dict[str, float] = {}  # files the server doesn't take, and when to try again
    self._next_cleanup = 0.

  def _show(self, text: str) -> None:
    if text != self._shown:
      self._params.put(STATUS_PARAM, text, block=True)
      self._shown = text

  def _forget_client(self) -> None:
    if self._client is not None:
      self._client.close()
      self._client = None

  def _at_home(self, host: str) -> bool:
    try:
      with open(self._routes_file) as f:
        return directly_connected(host, f.read())
    except (OSError, ValueError):
      return False

  def step(self, wifi: bool, metered: bool, now: float) -> float:
    """Sends one file at most. Returns how long to wait"""
    if now >= self._next_cleanup:
      self._next_cleanup = now + STALE_LOCK_S
      clear_stale_locks(self._root, now)
    address = self._params.get(ADDRESS_PARAM) or ""
    parsed = parse_address(address)
    if parsed is None:
      self._show("Enter address")
      return POLL_S
    if not wifi or metered or not self._at_home(parsed[0]):
      self._forget_client()
      self._show("Not in home Wi-Fi")
      return POLL_S
    try:
      return self._talk(address, now)
    except WrongServer:
      # never pair again by itself: this may be another device with the same address
      self._show("Wrong server")
    except ServerError as e:
      self._show({FULL: "Server is full", REFUSED: "Refused by server"}.get(e.status, f"Server error {e.status}"))
      cloudlog.error(f"local connect: server answered {e.status}")
    except Exception as e:
      self._show("Server not found")
      cloudlog.info(f"local connect: {type(e).__name__}")
    self._forget_client()
    return IDLE_S

  def _talk(self, address: str, now: float) -> float:
    pairing = self._params.get(PAIRING_PARAM)  # removed when the address is entered again
    if pairing is None or pairing.get("address") != address:
      pairing = self._make_pairing(address)
      self._params.put(PAIRING_PARAM, pairing, block=True)
    if pairing != self._pairing:
      self._forget_client()
      self._pairing = pairing
    if self._client is None:
      self._client = self._make_client(pairing)
      if not self._client.pair():
        self._show(f"Code {pairing_code(pairing)}")
        self._forget_client()
        return POLL_S

    for folder in bookmarks(self._root):  # before the files: the server must not delete them in between
      path = os.path.join(self._root, folder)
      if getxattr(path, BOOKMARKED_ATTR) is None:
        self._client.bookmark(folder)
        setxattr(path, BOOKMARKED_ATTR, b"1")  # only once, it can be removed on the server

    waiting = list(unsent(self._root, now))
    files = [f for f in waiting if self._skipped.get(f[2], 0.) <= now]
    if not files:
      self._show(f"{count(waiting)} refused" if waiting else "All drives sent")
      return IDLE_S
    self._show(f"{count(waiting)} left")
    folder, name, path = files[0]
    try:
      size = os.path.getsize(path)
      self._client.upload(folder, name, path)
      setxattr(path, SENT_ATTR, str(size).encode())
    except FileNotFoundError:  # the deleter was faster
      pass
    except ServerError as e:
      if e.status not in (400, 409, 422):
        raise
      self._skipped[path] = now + 600.  # the others first
      cloudlog.error(f"local connect: server answered {e.status} for {folder}/{name}")
      self._forget_client()
    return 0.


def main() -> None:
  params = Params()
  uploader = LocalUploader(params, Paths.log_root())
  sm = messaging.SubMaster(["deviceState"])
  while True:
    sm.update(0)
    device = sm["deviceState"]
    wifi = sm.alive["deviceState"] and device.networkType in (NetworkType.wifi, NetworkType.ethernet)
    time.sleep(uploader.step(wifi, device.networkMetered, time.time()))  # noqa: TID251


if __name__ == "__main__":
  main()

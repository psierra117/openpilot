#!/usr/bin/env python3
"""
Sends the drives to the local connect server. Only runs while the car is off and local connect is chosen (process_config.py).

Nothing is sent before all of this is true: Wi-Fi that isn't metered, the server's address is in that network, and the server
has the certificate from the pairing. So not in the car's hotspot, and not in a foreign network that uses the same addresses.

Minutes with a bookmark and the ones around them go first, then the oldest drive, because the deleter removes that one first when
the storage is full. Of each drive first the logs, then the small video, then the large ones. A file counts as sent once a server
has checked it, a new server doesn't get it again.

The small log of a minute stays when the deleter removes it before it was sent, for example after weeks without the home Wi-Fi. It
has everything for the statistics and the map, just no video. It is a hard link, so it takes no space while the minute is still there.

Pairing: the next server is a candidate until somebody has compared the code and confirmed it there. Until then the drives still
go to the old one.
"""
import os
import time
from collections.abc import Iterable, Iterator

from openpilot.cereal import log
import openpilot.cereal.messaging as messaging
from openpilot.common.hardware.hw import Paths
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.local_connect import (ADDRESS_PARAM, CANDIDATE_PARAM, PAIR_PARAM, PAIRED, PAIRING_PARAM, PAIRING_STATUS_PARAM, SHARED_FOLDERS,
                                                SYNC_STATUS_PARAM)
from openpilot.sunnypilot.local_connect.client import (Client, ServerError, WrongServer, directly_connected, find_servers, new_pairing, pairing_code,
                                                       parse_address)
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
SEARCH_S = 600.  # as long as the server stays open for it
SEARCH_AGAIN_S = 10.
CANDIDATE_S = 900.  # to compare the code and confirm it
NOTE_S = 120.
REFUSED, FULL = 403, 507
SMALL_LOG = "qlog.zst"  # about 0.5 MB per minute, the whole minute has about 80 MB
MAX_KEPT_LOGS = 2 * 10 ** 9  # bytes of minutes that are gone, about 70 hours


def rank(name: str) -> int:
  return 2 if name.endswith("camera.hevc") else 1 if name == "qcamera.ts" else 0


def count(files: list) -> str:
  return f"{len(files)} file{'' if len(files) == 1 else 's'}"


def total_size(paths: Iterable[str]) -> int:
  size = 0
  for path in paths:
    try:
      size += os.path.getsize(path)
    except OSError:  # deleted meanwhile
      pass
  return size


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


def kept_logs(root: str) -> str:
  """Next to the drives, because the deleter and loggerd own their folder"""
  return os.path.join(os.path.dirname(os.path.normpath(root)), "local_connect_logs")


def is_sent(path: str) -> bool:
  """Not from the cache: the same file also has another name"""
  try:
    return os.getxattr(path, SENT_ATTR) == str(os.path.getsize(path)).encode()
  except OSError:
    return False


def keep_logs(root: str, now: float) -> None:
  keep = kept_logs(root)
  os.makedirs(keep, exist_ok=True)
  for folder in listdir_by_creation(root):
    path, kept = os.path.join(root, folder, SMALL_LOG), os.path.join(keep, folder)
    try:
      if folder not in SHARED_FOLDERS and not os.path.exists(kept) and now - os.path.getmtime(path) >= SETTLED_S and not is_sent(path):
        os.link(path, kept)
    except OSError:  # no log, or deleted meanwhile
      pass
  left = []
  for file in os.scandir(keep):
    stat = file.stat(follow_symlinks=False)
    if is_sent(file.path):
      os.unlink(file.path)
    elif stat.st_nlink == 1:  # the minute is gone, so now it does take space
      left.append((stat.st_mtime, stat.st_size, file.path))
  size = sum(s for _, s, _ in left)
  for _, length, path in sorted(left):
    if size <= MAX_KEPT_LOGS:
      break
    os.unlink(path)
    size -= length


def unsent_logs(root: str) -> Iterator[tuple[str, str, str]]:
  """Of minutes that are gone"""
  keep = kept_logs(root)
  for folder in sorted(os.listdir(keep)) if os.path.isdir(keep) else []:
    path = os.path.join(keep, folder)
    if not os.path.exists(os.path.join(root, folder, SMALL_LOG)) and not is_sent(path):
      yield folder, SMALL_LOG, path


def unsent(root: str, now: float) -> Iterator[tuple[str, str, str]]:
  """(folder, name, path), in the order they are sent"""
  yield from unsent_logs(root)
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
  def __init__(self, params: Params, root: str, make_client=Client, make_pairing=new_pairing, routes_file: str = "/proc/net/route",
               find=find_servers):
    self._params, self._root, self._routes_file = params, root, routes_file
    self._make_client, self._make_pairing, self._find = make_client, make_pairing, find
    self._client: Client | None = None
    self._pairing: dict | None = None
    self._shown: dict[str, str] = {}
    self._search_until = self._next_search = self._next_ask = self._next_talk = 0.
    self._note = ("", 0.)  # what went wrong with pairing, for a while
    self._skipped: dict[str, float] = {}  # files the server doesn't take, and when to try again
    self._next_cleanup = self._next_keep = 0.

  def _show(self, text: str, param: str = SYNC_STATUS_PARAM) -> None:
    if text != self._shown.get(param):
      self._params.put(param, text, block=True)
      self._shown[param] = text

  def close(self) -> None:
    """The car is on: what was shown last isn't true any more"""
    self._show("Waits for car off")
    if self._params.get_bool(PAIR_PARAM):
      self._params.put_bool(PAIR_PARAM, False, block=True)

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
    if now >= self._next_keep:
      self._next_keep = now + SETTLED_S
      try:
        keep_logs(self._root, now)
      except OSError:
        cloudlog.exception("local connect: keeping the small logs failed")
    online = wifi and not metered
    self._pair_new(online, now)
    pairing = self._params.get(PAIRING_PARAM)
    parsed = parse_address(pairing["address"]) if pairing else None
    if pairing is None or parsed is None:
      self._forget_client()
      self._show("Not paired")
      return POLL_S
    if not online or not self._at_home(parsed[0]):
      self._forget_client()
      self._show("Not in home Wi-Fi")
      return POLL_S
    if now < self._next_talk and pairing == self._pairing and self.is_pairing():
      return POLL_S  # the old server may be gone for good, waiting for it would hold up the new one
    try:
      return self._talk(pairing, now)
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
    self._next_talk = now + IDLE_S
    return IDLE_S

  def is_pairing(self) -> bool:
    return self._params.get_bool(PAIR_PARAM) or self._params.get(CANDIDATE_PARAM) is not None

  def _pair_new(self, online: bool, now: float) -> None:
    if self._params.get_bool(PAIR_PARAM):
      self._search(online, now)
    candidate = self._params.get(CANDIDATE_PARAM)
    pairing = self._params.get(PAIRING_PARAM)
    if candidate is None and pairing is None and (address := self._params.get(ADDRESS_PARAM)):
      candidate = {"address": address}  # from an older version, which hadn't got to it yet
    if candidate is not None and self._next_ask <= now:
      self._next_ask = now + POLL_S
      self._ask(candidate, online, now)
    elif candidate is None and not self._params.get_bool(PAIR_PARAM):
      note, until = self._note
      self._show(note if now < until else PAIRED if pairing else "Not paired", PAIRING_STATUS_PARAM)

  def _search(self, online: bool, now: float) -> None:
    if not self._search_until:
      self._search_until, self._next_search = now + SEARCH_S, 0.
    found: list[str] = []
    if now < self._search_until and now >= self._next_search:
      self._show("Searching..." if online else "Not in home Wi-Fi", PAIRING_STATUS_PARAM)
      if online:
        try:
          with open(self._routes_file) as f:
            found = self._find(f.read())
        except (OSError, ValueError) as e:
          cloudlog.info(f"local connect: search failed, {type(e).__name__}")
      self._next_search = now + SEARCH_AGAIN_S
    if len(found) == 1:
      self._params.put(CANDIDATE_PARAM, {"address": found[0]}, block=True)
      self._next_ask = 0.
    elif found:
      self._note = "Several servers", now + NOTE_S  # don't guess
    elif now >= self._search_until:
      self._note = "No server found", now + NOTE_S
    else:
      return
    self._search_until = 0.
    self._params.put_bool(PAIR_PARAM, False, block=True)

  def _give_up(self, text: str, now: float) -> None:
    self._note = text, now + NOTE_S
    self._params.remove(CANDIDATE_PARAM)
    self._params.remove(ADDRESS_PARAM)

  def _ask(self, candidate: dict, online: bool, now: float) -> None:
    """Whether the next server is confirmed. The old one stays until then"""
    parsed = parse_address(candidate["address"])
    if parsed is None:
      self._give_up("Wrong address", now)
      return
    if "at" in candidate and not 0. <= now - candidate["at"] < CANDIDATE_S:
      self._give_up("Not confirmed", now)
      return
    if not online or not self._at_home(parsed[0]):
      self._show("Not in home Wi-Fi", PAIRING_STATUS_PARAM)
      return
    client = None
    try:
      if "cert" not in candidate:
        candidate = {**self._make_pairing(candidate["address"]), "at": now}
        self._params.put(CANDIDATE_PARAM, candidate, block=True)
      client = self._make_client(candidate)
      if not client.pair():
        self._show(f"Code {pairing_code(candidate)}", PAIRING_STATUS_PARAM)
        return
    except WrongServer:
      self._give_up("Wrong server", now)
      return
    except Exception as e:
      self._show("Server not found" if isinstance(e, OSError) else "Server error", PAIRING_STATUS_PARAM)
      cloudlog.info(f"local connect: pairing, {type(e).__name__}")
      return
    finally:
      if client is not None:
        client.close()
    # the pairing first: after a power loss in between, the same server is just asked again
    self._params.put(PAIRING_PARAM, {k: candidate[k] for k in ("address", "cert", "key")}, block=True)
    self._params.put(ADDRESS_PARAM, candidate["address"], block=True)
    self._params.remove(CANDIDATE_PARAM)
    self._note = "", 0.
    self._show(PAIRED, PAIRING_STATUS_PARAM)

  def _talk(self, pairing: dict, now: float) -> float:
    if pairing != self._pairing:
      self._forget_client()
      self._pairing = pairing
    if self._client is None:
      self._client = self._make_client(pairing)
      if not self._client.pair():
        self._show("Not confirmed")  # the server doesn't know this device any more
        self._note = f"Code {pairing_code(pairing)}", now + 3 * POLL_S
        self._forget_client()
        return POLL_S

    for folder in bookmarks(self._root):  # before the files: the server must not delete them in between
      path = os.path.join(self._root, folder)
      if getxattr(path, BOOKMARKED_ATTR) is None:
        self._client.bookmark(folder)
        setxattr(path, BOOKMARKED_ATTR, b"1")  # only once, it can be removed on the server

    waiting = list(unsent(self._root, now))
    files = [f for f in waiting if self._skipped.get(f[2], 0.) <= now]
    self._client.progress(len(files), total_size(path for _, _, path in files))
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
  try:
    while True:
      sm.update(0)
      device = sm["deviceState"]
      wifi = sm.alive["deviceState"] and device.networkType in (NetworkType.wifi, NetworkType.ethernet)
      wait = uploader.step(wifi, device.networkMetered, time.time())  # noqa: TID251
      while wait > 0.:
        time.sleep(min(wait, 1.))
        wait = 0. if uploader.is_pairing() else wait - 1.  # somebody is standing in front of it
  finally:
    uploader.close()


if __name__ == "__main__":
  main()

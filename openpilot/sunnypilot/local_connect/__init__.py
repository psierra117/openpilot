"""
Which service gets the drives (ConnectService): comma connect, a server in the home network (local connect) or none.

local_uploader sends them to the server while the car is off, see there. What was recorded while comma connect wasn't chosen is
held back from comma's uploader for good (hold_back): choosing comma connect again must not upload it.
"""
import os
from enum import IntEnum

from openpilot.common.params import Params
from openpilot.system.loggerd.xattr_cache import getxattr, setxattr

PARAM = "ConnectService"
LEGACY_PARAM = "CommaConnectEnabled"  # kept up to date, for an older version installed later
PAUSED_PARAM = "CommaConnectPaused"  # comma connect was off since its uploader ran last
# These stay on the device, sunnylink can't read them
ADDRESS_PARAM = "LocalConnectAddress"  # only for an older version, the address is part of the pairing
PAIRING_PARAM = "LocalConnectPairing"
CANDIDATE_PARAM = "LocalConnectCandidate"  # the next server. Replaces the pairing once it's confirmed there
# sunnylink shows these, but can only change the last one
SYNC_STATUS_PARAM = "ConnectSyncStatus"
PAIRING_STATUS_PARAM = "ConnectPairingStatus"
PAIR_PARAM = "ConnectPairNewServer"  # looks for a server that is open for pairing
PAIRED = "Paired"

HELD_BACK_ATTR = "user.comma.held_back"
SHARED_FOLDERS = ("boot", "crash")  # they stay, so their files are marked instead


class Service(IntEnum):
  comma = 0
  local = 1
  off = 2


def get_service(params: Params) -> Service:
  value = params.get(PARAM)
  if value is None:  # not chosen yet
    return Service.comma if params.get(LEGACY_PARAM, return_default=True) else Service.off
  try:
    return Service(value)
  except ValueError:
    return Service.off


def migrate(params: Params) -> None:
  if params.get(PARAM) is None:
    params.put(PARAM, int(get_service(params)), block=True)


def comma_connect_chosen(params: Params) -> bool:
  """Asked every few seconds by athenad's daemon, which always runs: so it also notes that comma connect is paused"""
  chosen = get_service(params) == Service.comma
  if not chosen and not params.get_bool(PAUSED_PARAM):
    params.put_bool(PAUSED_PARAM, True, block=True)
  if params.get_bool(LEGACY_PARAM) != chosen:
    params.put_bool(LEGACY_PARAM, chosen, block=True)
  return chosen


def _hold_back(path: str) -> None:
  try:
    setxattr(path, HELD_BACK_ATTR, b"1")
  except FileNotFoundError:  # deleted meanwhile
    pass


def hold_back(params: Params, root: str) -> None:
  """Before comma's uploader starts. An error stops it: better no upload than one too many"""
  if not params.get_bool(PAUSED_PARAM):
    return
  if os.path.isdir(root):
    for name in os.listdir(root):
      path = os.path.join(root, name)
      if name in SHARED_FOLDERS:
        for file in os.listdir(path):
          _hold_back(os.path.join(path, file))
      elif os.path.isdir(path):
        _hold_back(path)  # also counts for files that are added to it
  params.put_bool(PAUSED_PARAM, False, block=True)


def held_back(path: str) -> bool:
  try:
    return getxattr(path, HELD_BACK_ATTR) is not None
  except FileNotFoundError:
    return True

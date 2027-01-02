"""Settings for a backup on the server, and putting them back. The same params as sunnylink's backup, without what has to stay on the device"""
import hashlib
import json

from openpilot.common.params import ParamKeyFlag, ParamKeyType, Params
from openpilot.sunnypilot.local_link import Refused
from openpilot.sunnypilot.local_link.settings import Settings, allowed

NOT_SETTINGS = {"LiveDelay", "ModelManager_ModelsCache", "ModelManager_ModelsCache_Chestnut"}  # learned or downloaded, they change by themselves
CHANGED_WHILE_DRIVING = ("LongitudinalPersonality", "MqbFollowDistance")  # with the buttons in the car: no reason for a new backup
TYPES: dict = {ParamKeyType.BOOL: bool, ParamKeyType.INT: int, ParamKeyType.FLOAT: float, ParamKeyType.STRING: str, ParamKeyType.JSON: (dict, list)}
MAX_TEXT = 100_000


def keys(params: Params) -> list[str]:
  found = (k.decode() for k in params.all_keys(ParamKeyFlag.BACKUP))
  return sorted(k for k in found if allowed(k) and k not in NOT_SETTINGS and params.get_type(k) in TYPES)


def current(params: Params) -> dict:
  """None for what was never set: it has the default then, also after it's put back"""
  return {key: params.get(key) for key in keys(params)}


def digest(values: dict) -> str:
  return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()[:16]


def make(params: Params, settings: Settings) -> dict:
  """With titles, so that the page can show what differs"""
  values = current(params)
  names = {key: {"title": settings.local.title(settings.items[key]), "label": settings.label(key)} for key in values if key in settings.items}
  return {"values": values, "names": names, "digest": digest(values), "ignore": list(CHANGED_WHILE_DRIVING)}


def checked(params: Params, settings: Settings, values: dict) -> tuple[dict, list[str]]:
  """Those that can be written, with the right type, and the others: unknown in this version or not valid"""
  known, good, skipped = set(keys(params)), {}, []
  for key, value in values.items():
    if key not in known:
      skipped.append(key)
      continue
    if value is None:
      good[key] = None
      continue
    wanted = TYPES[params.get_type(key)]
    if wanted is float and isinstance(value, int) and not isinstance(value, bool):
      value = float(value)
    fits = isinstance(value, wanted) and (wanted is bool or not isinstance(value, bool)) and len(json.dumps(value)) <= MAX_TEXT
    if fits and key in settings.items:
      fits = settings.fits(key, value)
    if fits:
      good[key] = value
    else:
      skipped.append(key)
  return good, sorted(skipped)


def restore(params: Params, settings: Settings, values, expected) -> dict:
  """expected: the digest of the values that were compared on the page. What the backup doesn't know stays as it is"""
  if not isinstance(values, dict) or not values:
    raise Refused("value")
  now = current(params)
  if digest(now) != expected:
    raise Refused("changed")
  good, skipped = checked(params, settings, values)
  if not good:
    raise Refused("value")
  changed = 0
  for key, value in good.items():
    if value == now[key]:
      continue
    if not params.get_bool("IsOffroad"):
      raise Refused("driving")
    if value is None:
      params.remove(key)
    else:
      params.put(key, value, block=True)
    changed += 1
  return {"changed": changed, "skipped": skipped}

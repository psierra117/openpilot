"""
The settings of sunnylink's settings_ui.json for a menu on the device itself: evaluates the rules the app evaluates
otherwise, reads and writes the params. No UI in here.
"""
import json
import operator
import os
from collections.abc import Callable

from openpilot.common.params import ParamKeyType, Params
from openpilot.sunnypilot.sunnylink.capabilities import generate_capabilities

SETTINGS_PATH = os.path.join(os.path.dirname(__file__), "settings_ui.json")

OPS = {">": operator.gt, "<": operator.lt, ">=": operator.ge, "<=": operator.le, "==": operator.eq, "!=": operator.ne}
UNSET_VALUES = {ParamKeyType.BOOL: False, ParamKeyType.INT: 0, ParamKeyType.FLOAT: 0.0, ParamKeyType.STRING: ""}

# Not in the menu: the language has its own, and Quickboot needs more than its param
SKIPPED_KEYS = {"LanguageSetting", "QuickBootToggle"}
STORED_IN_MPH = {"LaneTurnValue"}
KPH_PER_MPH = 1.609344

TEST_MODES = ("JoystickDebugMode", "LateralManeuverMode", "LongitudinalManeuverMode")
# Turned off together with turning the key on, as in the device's other menus
TURNS_OFF = {
  **{mode: tuple(m for m in TEST_MODES if m != mode) for mode in TEST_MODES},
  "ToyotaEnforceStockLongitudinal": ("AlphaLongitudinalEnabled", "ToyotaStopAndGoHack", "ToyotaTSS2Smooth"),
}
NEEDS_CYCLE = {"LateralManeuverMode", "LongitudinalManeuverMode"}
# These ask before they change
CONFIRM_KEYS = {
  *TEST_MODES, *TURNS_OFF, "AdbEnabled", "AlphaLongitudinalEnabled", "CustomTorqueParams", "DisableUpdates", "EnforceTorqueControl",
  "IntelligentCruiseButtonManagement", "Mads", "NeuralNetworkLateralControl", "OffroadMode", "OpenpilotEnabledToggle", "SshEnabled",
  "TorqueParamsOverrideEnabled", "ToyotaEnhancedBsm", "ToyotaStopAndGoHack", "ToyotaTSS2Smooth",
}


def load_settings(path: str = SETTINGS_PATH) -> dict:
  with open(path) as f:
    return json.load(f)


def _rules(node: dict, kind: str) -> list[dict]:
  return node.get(kind) or []


def flatten_items(items: list[dict], visibility: list[dict], enablement: list[dict]) -> list[dict]:
  """Items and their sub items in one list. Each gets the rules of what it is in"""
  out = []
  for item in items:
    item = {**item, "visibility": visibility + _rules(item, "visibility"), "enablement": enablement + _rules(item, "enablement")}
    if item["widget"] in ("toggle", "option", "multiple_button", "info") and item["key"] not in SKIPPED_KEYS:
      out.append(item)
    out += flatten_items(item.pop("sub_items", None) or [], item["visibility"], item["enablement"])
  return out


def flatten_section(section: dict) -> list[dict]:
  visibility, enablement = _rules(section, "visibility"), _rules(section, "enablement")
  out = flatten_items(section.get("items") or [], visibility, enablement)
  for sub in section.get("sub_panels") or []:
    trigger = [sub["trigger_condition"]] if sub.get("trigger_condition") else []
    out += flatten_items(sub.get("items") or [], visibility + trigger + _rules(sub, "visibility"), enablement + _rules(sub, "enablement"))
  return out


class LocalSettings:
  """A snapshot of the params and the car. Call refresh to update it, rules and values are read many times per frame"""
  def __init__(self, params: Params, is_offroad: Callable[[], bool], is_engaged: Callable[[], bool]):
    self.params = params
    self.is_offroad = is_offroad
    self.is_engaged = is_engaged
    self.version = 0
    self._known = {k.decode() for k in params.all_keys()}
    self._values: dict = {}
    self.caps: dict = {}

  def refresh(self, capabilities: bool = True) -> None:
    self._values.clear()
    if capabilities or not self.caps:
      self.caps = generate_capabilities(self.params)
    self.version += 1

  def read(self, key: str):
    """None for a param without a value and default"""
    if key not in self._values:
      self._values[key] = self.params.get(key, return_default=True) if key in self._known else None
    return self._values[key]

  def value(self, key: str):
    value = self.read(key)
    if value is None and key in self._known:
      return UNSET_VALUES.get(self.params.get_type(key))
    return value

  def passes(self, rule: dict) -> bool:
    kind = rule.get("type")
    if kind == "offroad_only":
      return self.is_offroad()
    if kind == "not_engaged":
      return not self.is_engaged()
    if kind == "capability":
      return rule["field"] in self.caps and self.caps[rule["field"]] == rule["equals"]
    if kind == "param":
      return self.value(rule["key"]) == rule["equals"]
    if kind == "param_compare":
      value = self.value(rule["key"])
      return isinstance(value, int | float) and rule["op"] in OPS and OPS[rule["op"]](value, rule["value"])
    if kind == "not":
      return not self.passes(rule["condition"]) if self._supported(rule["condition"]) else False
    if kind == "any":
      return any(self.passes(r) for r in rule["conditions"])
    if kind == "all":
      return all(self.passes(r) for r in rule["conditions"])
    return False

  def _supported(self, rule: dict) -> bool:
    # an unknown rule fails, also inside a not
    kind = rule.get("type")
    if kind == "not":
      return self._supported(rule["condition"])
    if kind in ("any", "all"):
      return all(self._supported(r) for r in rule["conditions"])
    return kind in ("offroad_only", "not_engaged", "capability", "param", "param_compare")

  def visible(self, item: dict) -> bool:
    return item["key"] in self._known and all(self.passes(r) for r in item["visibility"])

  def enabled(self, item: dict) -> bool:
    # RecordFrontLock and AlwaysOnDMLock
    locked = f"{item['key']}Lock" in self._known and bool(self.value(f"{item['key']}Lock"))
    return self.is_offroad() and not locked and all(self.passes(r) for r in item["enablement"])

  def option_enabled(self, item: dict, option: dict) -> bool:
    return self.enabled(item) and all(self.passes(r) for r in _rules(option, "enablement"))

  # *** values ***

  def title(self, item: dict) -> str:
    suffix = item.get("title_param_suffix")
    if not suffix:
      return item["title"]
    value = self.value(suffix["param"])
    text = suffix["values"].get(str(value).lower() if isinstance(value, bool) else str(value), "")
    return f"{item['title']} {text}".strip()

  def _is_metric(self) -> bool:
    return bool(self.value("IsMetric"))

  def unit(self, item: dict) -> str:
    unit = item.get("unit") or ""
    if isinstance(unit, dict):
      return unit["metric"] if self._is_metric() else unit["imperial"]
    return {"meters": "m", "second": "s"}.get(unit, unit)

  @staticmethod
  def numbers(item: dict) -> list:
    """The values to choose from, as they are stored"""
    low, high, step = item["min"], item["max"], item["step"]
    values = [round(low + i * step, 4) for i in range(int(round((high - low) / step)) + 1)]
    return [int(v) if isinstance(step, int) else v + 0.0 for v in values]  # + 0.0: no -0.0

  def number_label(self, item: dict, value) -> str:
    if item["key"] in STORED_IN_MPH and self._is_metric():
      value = round(value * KPH_PER_MPH)
    step = item["step"]
    decimals = 0 if isinstance(step, int) else len(str(step).split(".")[1])
    return f"{value:.{decimals}f}"

  def number_index(self, item: dict) -> int:
    numbers, value = self.numbers(item), self.value(item["key"])
    return min(range(len(numbers)), key=lambda i: abs(numbers[i] - value))

  def option_index(self, item: dict) -> int | None:
    """None if the stored value isn't one of the options"""
    value = self.read(item["key"])
    for i, option in enumerate(item["options"]):
      if option["value"] == ("" if value is None else value):
        return i
    if value is None:
      value = self.value(item["key"])
      return next((i for i, o in enumerate(item["options"]) if o["value"] == value), None)
    return None

  def label(self, item: dict) -> str:
    if item["widget"] == "info":
      return str(self.value(item["key"]) or "")
    if "options" in item:
      idx = self.option_index(item)
      return item["options"][idx]["label"] if idx is not None else str(self.value(item["key"]))
    return f"{self.number_label(item, self.value(item['key']))} {self.unit(item)}".strip()

  def write(self, item: dict, value, option: dict | None = None) -> bool:
    """Checks the rules again: the car may have been turned on since the tile was drawn"""
    key = item["key"]
    self.refresh()
    if not (self.visible(item) and (self.option_enabled(item, option) if option else self.enabled(item))):
      return False

    if value == "" and self.params.get_type(key) != ParamKeyType.STRING:
      self.params.remove(key)
    else:
      cast = {ParamKeyType.BOOL: bool, ParamKeyType.INT: int, ParamKeyType.FLOAT: float}.get(self.params.get_type(key), str)
      self.params.put(key, cast(value), block=True)
    if value is True:
      for other in TURNS_OFF.get(key, ()):
        if self.params.get_bool(other):
          self.params.put_bool(other, False, block=True)
    if item.get("needs_onroad_cycle") or key in NEEDS_CYCLE:
      self.params.put_bool("OnroadCycleRequested", True, block=True)
    self.refresh()
    return True

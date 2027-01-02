"""The settings for the server's page. It gets them ready to show: all rules are evaluated here, and again before anything is written"""
from openpilot.common.params import Params
from openpilot.sunnypilot.local_link import KEPT_BACK, Refused
from openpilot.sunnypilot.sunnylink.athena.params_guard import BLOCKED_PARAMS, is_local_param
from openpilot.sunnypilot.sunnylink.local_settings import CONFIRM_KEYS, LocalSettings, flatten_items, flatten_section, load_settings


def allowed(key: str) -> bool:
  return key not in KEPT_BACK and key not in BLOCKED_PARAMS and not is_local_param(key)


def same(a, b) -> bool:
  """1 and 1.0 are the same after JSON, but True isn't 1"""
  return isinstance(a, bool) == isinstance(b, bool) and isinstance(a, str) == isinstance(b, str) and a == b


Section = tuple[str, str, list[dict]]  # title, description and items


class Settings:
  def __init__(self, params: Params):
    self.local = LocalSettings(params, lambda: params.get_bool("IsOffroad"), lambda: params.get_bool("IsEngaged"))
    data = load_settings()
    self._groups: list[tuple[str, list[Section]]] = []
    for panel in sorted(data["panels"], key=lambda p: p.get("order", 0)):
      sections = panel.get("sections") or [{"items": panel.get("items") or []}]
      shown: list[Section] = [(str(s.get("title") or ""), str(s.get("description") or ""), flatten_section(s)) for s in sections]
      self._add(panel["label"], shown)
    for brand, vehicle in data["vehicle_settings"].items():
      of_brand = [{"type": "capability", "field": "brand", "equals": brand}]
      self._add(vehicle["title"], [("", "", flatten_items(vehicle["items"], of_brand, []))])
    self.items = {item["key"]: item for _, sections in self._groups for _, _, items in sections for item in items}

  def _add(self, title: str, sections: list[Section]) -> None:
    self._groups.append((title, [(name, text, [i for i in items if allowed(i["key"]) and i["widget"] != "info"]) for name, text, items in sections]))

  def choices(self, item: dict) -> list[dict]:
    """value, label and the option they belong to"""
    if item["widget"] == "toggle":
      return [{"value": value, "label": "On" if value else "Off"} for value in (False, True)]
    if "options" in item:
      return [{"value": o["value"], "label": o["label"], "option": o} for o in item["options"]]
    unit = self.local.unit(item)
    return [{"value": n, "label": f"{self.local.number_label(item, n)} {unit}".strip()} for n in self.local.numbers(item)]

  def label(self, key: str) -> str:
    item = self.items[key]
    return ("On" if self.local.value(key) else "Off") if item["widget"] == "toggle" else self.local.label(item)

  def _show(self, item: dict) -> dict:
    shown = {"key": item["key"], "title": self.local.title(item), "help": "\n".join(t for t in (item.get("description"), item.get("details")) if t),
             "toggle": item["widget"] == "toggle", "value": self.local.value(item["key"]), "label": self.label(item["key"]),
             "enabled": self.local.enabled(item), "confirm": item["key"] in CONFIRM_KEYS}
    if item["widget"] != "toggle":
      shown["choices"] = [{"value": c["value"], "label": c["label"]} |
                          ({} if "option" not in c or self.local.option_enabled(item, c["option"]) else {"off": True}) for c in self.choices(item)]
    return shown

  def page(self) -> list[dict]:
    """What can be seen now"""
    groups = []
    for title, sections in self._groups:
      shown = [{"title": name, "help": text, "items": [self._show(i) for i in items if self.local.visible(i)]} for name, text, items in sections]
      if shown := [s for s in shown if s["items"]]:
        groups.append({"title": title, "sections": shown})
    return groups

  def find(self, key: str, value) -> dict | None:
    """The choice with this value, which then has the right type"""
    return next((c for c in self.choices(self.items[key]) if same(c["value"], value)), None)

  def fits(self, key: str, value) -> bool:
    """For a backup: a number may also be between the steps, other menus can have set it"""
    item = self.items[key]
    if "min" in item and isinstance(value, int | float) and not isinstance(value, bool):
      return item["min"] <= value <= item["max"]
    return self.find(key, value) is not None

  def set(self, key, value) -> None:
    if not isinstance(key, str) or key not in self.items:
      raise Refused("unknown")
    choice = self.find(key, value)
    if choice is None:
      raise Refused("value")
    if not self.local.is_offroad():
      raise Refused("driving")
    if not self.local.write(self.items[key], choice["value"], choice.get("option")):
      raise Refused("rules")

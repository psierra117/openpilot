import pytest

from openpilot.common.params import ParamKeyType, Params
from openpilot.sunnypilot.sunnylink import local_settings as ls

OFFROAD = [{"type": "offroad_only"}]
UNKNOWN = {"type": "new_rule"}


def make(offroad=True, engaged=False, **caps):
  settings = ls.LocalSettings(Params(), lambda: offroad, lambda: engaged)
  settings.refresh()
  settings.caps |= caps
  return settings


def all_items():
  data = ls.load_settings()
  items = [i for panel in data["panels"] for section in panel["sections"] for i in ls.flatten_section(section)]
  return items + [i for vehicle in data["vehicle_settings"].values() for i in ls.flatten_items(vehicle["items"], [], [])]


ITEMS = all_items()


def free(item):
  return {**item, "visibility": [], "enablement": []}


@pytest.fixture(autouse=True)
def clean_params():
  for item in ITEMS:
    Params().remove(item["key"])


def test_all_settings_are_there():
  def keys(node):
    if isinstance(node, dict):
      return ({node["key"]} if "widget" in node else set()).union(*map(keys, node.values()))
    return set().union(*map(keys, node)) if isinstance(node, list) else set()

  assert keys(ls.load_settings()) - {i["key"] for i in ITEMS} == ls.SKIPPED_KEYS
  known = {k.decode() for k in Params().all_keys()}
  assert {i["key"] for i in ITEMS} <= known and ls.CONFIRM_KEYS <= known


@pytest.mark.parametrize("item", [i for i in ITEMS if i["widget"] != "info"], ids=lambda i: i["key"])
def test_every_value_can_be_written(item):
  settings, item = make(), free(item)
  assert settings.label(item) if item["widget"] != "toggle" else True
  if item["widget"] == "toggle":
    for value in (True, False):
      assert settings.write(item, value) and settings.value(item["key"]) == value
  elif "options" in item:
    for i, option in enumerate(item["options"]):
      assert settings.write(item, option["value"], {"value": option["value"]}) and settings.option_index(item) == i
  else:
    numbers = settings.numbers(item)
    assert numbers[0] == item["min"] and numbers[-1] == pytest.approx(item["max"])
    assert len({settings.number_label(item, n) for n in numbers}) == len(numbers)
    for i in (0, len(numbers) // 2, len(numbers) - 1):
      assert settings.write(item, numbers[i]) and settings.number_index(item) == i


@pytest.mark.parametrize("rule,result", [
  ({"type": "offroad_only"}, True), ({"type": "not_engaged"}, True),
  ({"type": "capability", "field": "brand", "equals": "volkswagen"}, True), ({"type": "capability", "field": "nope", "equals": False}, False),
  ({"type": "param", "key": "Mads", "equals": True}, False), ({"type": "param", "key": "SpeedLimitMode", "equals": 1}, True),
  ({"type": "param_compare", "key": "SpeedLimitMode", "op": ">", "value": 0}, True),
  ({"type": "param_compare", "key": "SpeedLimitMode", "op": "~", "value": 0}, False),
  ({"type": "any", "conditions": [UNKNOWN, {"type": "offroad_only"}]}, True), ({"type": "all", "conditions": [UNKNOWN, {"type": "offroad_only"}]}, False),
  ({"type": "not", "condition": {"type": "offroad_only"}}, False), ({"type": "not", "condition": UNKNOWN}, False), (UNKNOWN, False),
])
def test_rules(rule, result):
  Params().put_bool("Mads", False, block=True)
  assert make(brand="volkswagen").passes(rule) is result


def test_rules_are_inherited():
  vis, trigger, en = ({"type": "param", "key": k, "equals": True} for k in ("a", "b", "c"))
  item = {"key": "Mads", "widget": "toggle", "title": "", "enablement": OFFROAD, "sub_items": [{"key": "QuietMode", "widget": "toggle", "title": ""}]}
  section = {"visibility": [vis], "enablement": [en], "items": [], "sub_panels": [{"trigger_condition": trigger, "items": [item]}]}
  mads, sub = ls.flatten_section(section)
  assert mads["visibility"] == sub["visibility"] == [vis, trigger] and mads["enablement"] == sub["enablement"] == [en, *OFFROAD]


def test_nothing_is_written_onroad_or_locked():
  item = next(i for i in ITEMS if i["key"] == "AlwaysOnDM")
  assert not make(offroad=False).write(item, True) and Params().get("AlwaysOnDM") is None
  Params().put_bool("AlwaysOnDMLock", True, block=True)
  assert not make().write(item, True)
  Params().remove("AlwaysOnDMLock")
  assert make().write(item, True)


def test_option_rules_and_unknown_value():
  item = next(i for i in ITEMS if i["key"] == "SpeedLimitMode")
  assist = item["options"][3]
  settings = make()  # without a car
  assert not settings.option_enabled(item, assist) and not settings.write(item, 3, assist)
  assert settings.write(item, 2, item["options"][2])
  Params().put("SpeedLimitMode", 99, block=True)
  settings.refresh()
  assert settings.option_index(item) is None and settings.label(item) == "99"


def test_side_effects():
  def on(key):
    assert make().write(free(next(i for i in ITEMS if i["key"] == key)), True)
  modes = lambda: [Params().get_bool(m) for m in ls.TEST_MODES]  # noqa: E731
  for i, mode in enumerate(ls.TEST_MODES):
    on(mode)
    assert modes() == [j == i for j in range(3)]
  Params().put_bool("AlphaLongitudinalEnabled", True, block=True)
  Params().remove("OnroadCycleRequested")
  on("ToyotaEnforceStockLongitudinal")
  assert not Params().get_bool("AlphaLongitudinalEnabled") and Params().get_bool("OnroadCycleRequested")


def test_labels():
  def label(key, value, metric=True):
    Params().put_bool("IsMetric", metric, block=True)
    item = next(i for i in ITEMS if i["key"] == key)
    Params().put(key, value, block=True)
    return make().label(item)
  assert label("LaneTurnValue", 19.0) == "31 km/h" and label("LaneTurnValue", 19.0, False) == "19 mph"  # stored in mph
  assert label("SpeedLimitAssistMaxSpeed", 120) == "120 km/h" and label("CameraOffset", -0.05) == "-0.05 m"
  tune = next(i for i in ITEMS if i["key"] == "TorqueControlTune")
  assert Params().get_type("TorqueControlTune") == ParamKeyType.FLOAT and make().label(tune) == "Default (v1.0)"

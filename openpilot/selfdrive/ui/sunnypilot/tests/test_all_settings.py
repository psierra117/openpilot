from types import SimpleNamespace

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.layouts.settings import initial_cruise_speed
from openpilot.selfdrive.ui.mici.layouts.settings.developer import AlphaLongConfirmPage
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
from openpilot.selfdrive.ui.sunnypilot.mici.layouts import all_settings, assist_max_speed
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.settings import SettingsLayoutSP
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib import text_measure
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets import label
from openpilot.system.ui.lib import wrap_text


@pytest.fixture
def pushed(monkeypatch):
  def measure(font, text, size, spacing=0):
    return SimpleNamespace(x=len(text) * size * 0.6, y=float(size))

  stack: list = []
  monkeypatch.setattr(gui_app, "texture", lambda path, w=50, h=50, **kwargs: SimpleNamespace(width=w, height=h, id=1))
  monkeypatch.setattr(gui_app, "font", lambda *args, **kwargs: SimpleNamespace(texture=SimpleNamespace(id=1)))
  monkeypatch.setattr(gui_app, "push_widget", lambda w: (stack.append(w), w.show_event()))
  for module in (text_measure, label, wrap_text, initial_cruise_speed):
    monkeypatch.setattr(module, "measure_text_cached", measure)
  monkeypatch.setattr(ui_state, "started", False)
  monkeypatch.setattr(all_settings.rl, "get_time", lambda: 0.0)
  for key in ("QuietMode", "MaxTimeOffroad", "DisengageOnAccelerator", "OffroadMode", "SpeedLimitAssistMaxSpeed", "BlinkerPauseLateralControl"):
    Params().remove(key)
  return stack


def tiles(page):
  return page._scroller.items


def tile(settings, key):
  items = [i for p in all_settings.load_settings()["panels"] for s in p["sections"] for i in all_settings.flatten_section(s)]
  item = {**next(i for i in items if i["key"] == key), "visibility": [], "enablement": []}
  return all_settings.make_tile(settings, item)


def test_every_page_opens(pushed):
  all_settings.open_all_settings({})
  root = pushed[-1]
  found = []

  def walk(page):
    for t in tiles(page):
      if isinstance(t, all_settings.PageButton):
        t._open()
        assert t._page is pushed[-1]
        walk(t._page)
      else:
        found.append(t._item["key"])
        if isinstance(t, all_settings.ValueTile):
          t._click_callback()
          assert isinstance(pushed[-1], all_settings.OptionPage if "options" in t._item else all_settings.NumberDial)
  walk(root)
  assert len(found) == len(set(found)) > 90
  assert [t.text for t in tiles(root)][:3] == ["Steering", "Cruise", "Display"]


def test_toggle_option_and_dial(pushed):
  settings = all_settings.make_settings()
  settings.refresh()
  toggle = tile(settings, "QuietMode")
  toggle._on_toggle(True)
  assert Params().get_bool("QuietMode") and toggle._sync()._checked

  value = tile(settings, "MaxTimeOffroad")
  page = all_settings.OptionPage(value)
  page.dismiss = lambda callback: callback()  # ty: ignore[invalid-assignment, not-callable]
  assert [t.text for t in tiles(page) if t._checked] == ["30h (Default)"]
  tiles(page)[5]._on_select(True)
  assert Params().get("MaxTimeOffroad") == 60 and value._sync().value == "1h"

  dial = all_settings.NumberDial(tile(settings, "SpeedLimitAssistMaxSpeed"))
  dial._speed_scroller.show_event()
  dial._speed_scroller._lock(0)
  assert Params().get("SpeedLimitAssistMaxSpeed") == 50


def test_secure_areas_status_is_shown_without_a_tap(pushed):
  settings = all_settings.make_settings()
  item = next(i for p in all_settings.load_settings()["panels"] for s in p["sections"] for i in all_settings.flatten_section(s)
              if i["key"] == "SecureAreasStatus")
  Params().put_bool("PauseVideoSecureAreas", False, block=True)
  settings.refresh()
  info = all_settings.make_tile(settings, item)
  assert isinstance(info, all_settings.InfoTile) and not info._sync()._shown
  Params().put_bool("PauseVideoSecureAreas", True, block=True)
  Params().put("SecureAreasStatus", "Dec 30, 2026: 7294 in DE, AT, CH", block=True)
  settings.refresh()
  status = all_settings.make_tile(settings, item)
  assert isinstance(status, all_settings.InfoTile) and status._sync()._shown and status._click_callback is None
  assert status.value == "Dec 30, 2026: 7294 in DE, AT, CH"


def test_confirmation(pushed):
  settings = all_settings.make_settings()
  settings.refresh()
  toggle = tile(settings, "OffroadMode")
  toggle._checked = True  # BigToggle flips before the callback
  toggle._on_toggle(True)
  assert isinstance(pushed[-1], BigConfirmationDialog) and not toggle._checked and not Params().get_bool("OffroadMode")
  pushed[-1]._confirm_callback()
  assert Params().get_bool("OffroadMode")
  Params().remove("OffroadMode")
  tile(settings, "AlphaLongitudinalEnabled")._on_toggle(True)
  assert isinstance(pushed[-1], AlphaLongConfirmPage) and not Params().get_bool("AlphaLongitudinalEnabled")


def test_only_offroad(pushed, monkeypatch):
  settings = all_settings.make_settings()
  settings.refresh()
  toggle = tile(settings, "QuietMode")
  layout = SettingsLayoutSP()
  button = next(t for t in layout._scroller.items if getattr(t, "text", "") == "all settings")
  assert button.is_visible and toggle.enabled
  monkeypatch.setattr(ui_state, "started", True)
  assert not button.is_visible and not toggle.enabled
  toggle._write(True)
  assist_max_speed.set_assist_max_speed(60)
  count = len(pushed)
  all_settings.open_all_settings({})
  assert len(pushed) == count and not Params().get_bool("QuietMode") and Params().get("SpeedLimitAssistMaxSpeed") is None


def test_a_broken_file_does_not_crash(pushed, monkeypatch):
  monkeypatch.setattr(all_settings, "load_settings", dict)
  all_settings.open_all_settings({})
  assert not pushed

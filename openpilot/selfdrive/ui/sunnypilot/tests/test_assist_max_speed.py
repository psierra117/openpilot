from types import SimpleNamespace

import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.layouts.settings import initial_cruise_speed
from openpilot.selfdrive.ui.sunnypilot.mici.layouts import assist_max_speed as ams
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode
from openpilot.system.ui.lib.application import gui_app


@pytest.fixture
def tiles(monkeypatch):
  monkeypatch.setattr(gui_app, "texture", lambda *args, **kwargs: SimpleNamespace(width=1, height=1))
  monkeypatch.setattr(gui_app, "font", lambda *args, **kwargs: None)
  monkeypatch.setattr(initial_cruise_speed, "measure_text_cached", lambda *args, **kwargs: SimpleNamespace(x=100.))
  monkeypatch.setattr(ui_state, "speed_limit_mode", Mode.assist, raising=False)
  monkeypatch.setattr(ui_state, "is_metric", True)
  for key in (ams.PARAM, ams.ENABLED_PARAM, "InitialCruiseSpeedKph"):
    Params().remove(key)
  toggle = ams.AssistMaxSpeedToggle()
  return toggle, ams.AssistMaxSpeedButton(toggle)


def test_visibility(tiles, monkeypatch):
  toggle, button = tiles
  assert toggle.is_visible and not button.is_visible
  Params().put_bool(ams.ENABLED_PARAM, True, block=True)
  toggle.refresh()
  assert toggle.is_visible and button.is_visible
  monkeypatch.setattr(ui_state, "speed_limit_mode", Mode.warning)
  assert not toggle.is_visible and not button.is_visible


def test_dial_only_saves_the_assist_max_speed(tiles):
  _, button = tiles
  assert button.value == "120 kph"
  scroller = button._picker._speed_scroller
  scroller._options, idx = scroller._get_options()
  assert (scroller._options[0], scroller._options[idx], scroller._options[-1]) == (50, 120, 145)
  scroller._lock(idx + 2)
  assert Params().get(ams.PARAM) == 130 and button.value == "130 kph"
  assert Params().get("InitialCruiseSpeedKph") is None


def test_initial_max_speed_still_saves_its_own_param(tiles):
  scroller = initial_cruise_speed.InitialCruiseSpeedPicker(lambda: None)._speed_scroller
  scroller._options, _ = scroller._get_options()
  scroller._lock(2)
  assert Params().get("InitialCruiseSpeedKph") == 50 and Params().get(ams.PARAM) is None

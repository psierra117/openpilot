from types import SimpleNamespace as NS

import pytest
import raylib_nb as rl

from opendbc.car.structs import car
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import lead_display_test as module

Gear = car.CarState.GearShifter


@pytest.mark.parametrize("on,gear,enabled,hidden,shown", [(True, Gear.park, False, False, True), (False, Gear.park, False, False, False),
                                                          (True, Gear.drive, False, False, False), (True, Gear.park, True, False, False),
                                                          (True, Gear.park, False, True, False)])
def test_when_it_is_shown(monkeypatch, on, gear, enabled, hidden, shown):
  drawn = []
  monkeypatch.setattr(module, "ui_state", NS(lead_display_test=on, sm={"carState": NS(standstill=True, gearShifter=gear), "selfdriveState": NS(enabled=enabled)}))
  monkeypatch.setattr(module.gui_app, "font", lambda weight: None)
  monkeypatch.setattr(module, "measure_text_cached", lambda font, text, size: rl.Vector2(100, size))
  monkeypatch.setattr(module.rl, "draw_rectangle_rec", lambda *args: None)
  monkeypatch.setattr(module.rl, "draw_text_ex", lambda font, text, *args: drawn.append(text))
  screen = module.LeadDisplayTestScreen()
  screen.render(rl.Rectangle(0, 0, 464, 240), hidden)
  assert not screen._broken and bool(drawn) == shown

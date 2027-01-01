from types import SimpleNamespace as NS

import pytest
import raylib_nb as rl

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import distance_warning as module
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import junction_icon, leaf_icon, no_video_icon, speed_limit_ahead

WIDE, NARROW = rl.Rectangle(72, 0, 464, 240), rl.Rectangle(0, 0, 275, 240)
DT = 0.05


def step(check, seconds=DT, gap=0.8, kph=100., present=True, brake=False, accel=0.):
  CS = NS(vEgo=kph / 3.6, brakePressed=brake, aEgo=accel)
  for _ in range(round(seconds / DT)):
    check.update(CS, NS(present=present, dRel=gap * kph / 3.6))
  return check.active


def test_only_after_three_seconds():
  check = module.TooClose(DT)
  assert not step(check, 2.8) and step(check, 0.3)
  assert step(check, gap=0.95) and not step(check, gap=1.05) and not step(check, 2.8)


@pytest.mark.parametrize("state", [{"gap": 0.95}, {"gap": 1.45}, {"kph": 58.}, {"present": False}, {"brake": True}, {"accel": -1.}])
def test_when_it_isnt_shown(state):
  assert not step(module.TooClose(DT), 10., **state)
  check = module.TooClose(DT)
  assert step(check, 4.)
  if state not in ({"gap": 0.95}, {"kph": 58.}):  # these don't start it, but don't end it either
    assert not step(check, 0.6, **state)


def test_a_short_dropout():
  check = module.TooClose(DT)
  assert step(check, 4.) and step(check, 0.4, present=False) and step(check, 1.) and not step(check, 0.6, present=False)


class FakeSM(dict):
  alive = {"radarState": True, "carState": True}


def draw(monkeypatch, on=True, hidden_last=False):
  drawn, text = [], []
  monkeypatch.setattr(module.gui_app, "texture", lambda path, *size: path)
  monkeypatch.setattr(module.gui_app, "font", lambda *args: None)
  monkeypatch.setattr(module, "measure_text_cached", lambda font, t, size: rl.Vector2(len(t) * size / 2, size))
  monkeypatch.setattr(module.rl, "draw_texture_ex", lambda icon, *args: drawn.append(icon))
  monkeypatch.setattr(module, "ui_state", NS(distance_warning=on, sm=FakeSM(carState=NS(vEgo=30., brakePressed=False, aEgo=0.),
                                                                           radarState=NS(leadOne=NS(present=True, dRel=20.)))))
  warning = module.DistanceWarning()
  for _ in range(int(4 * module.gui_app.target_fps)):
    warning.render(WIDE, False, lambda font, t, *args: text.append(t))
  if hidden_last:
    drawn.clear()
    text.clear()
    warning.render(WIDE, True, lambda font, t, *args: text.append(t))
  assert not warning._broken
  return bool(drawn), set(text)


def test_what_it_draws(monkeypatch):
  assert draw(monkeypatch) == (True, {"Increase", "Distance"})
  assert draw(monkeypatch, on=False) == (False, set())
  with open(f"{BASEDIR}/openpilot/selfdrive/assets/icons_mici/onroad/too_close.png", "rb") as f:
    assert f.read(8) == b"\x89PNG\r\n\x1a\n"


def test_an_alert_takes_its_place_at_once(monkeypatch):
  assert draw(monkeypatch, hidden_last=True) == (False, set())


def centered(center, width, height):
  return center[0] - width / 2, center[1] - height / 2, center[0] + width / 2, center[1] + height / 2


def overlap(a, b):
  return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


@pytest.mark.parametrize("rect", [WIDE, NARROW])
def test_it_covers_nothing(rect):
  x, y, width, height = module.box(rect)
  own = (x + 5, y + 5, x + width - 5, y + height)  # without its shadow
  assert own[3] <= rect.y + 205  # the torque bar
  assert own[1] >= rect.y + speed_limit_ahead.MARGIN + 2 * speed_limit_ahead.RADIUS  # the signs and their distances
  assert not overlap(own, centered(no_video_icon.position(rect), *no_video_icon.SIZE))
  assert not overlap(own, centered(junction_icon.position(rect), junction_icon.SIZE, junction_icon.SIZE))
  if rect is WIDE:  # beside the navigation there isn't room for everything at once
    for blind_spot in (False, True):
      assert not overlap(own, centered(leaf_icon.position(rect, blind_spot), leaf_icon.SIZE - 14, leaf_icon.SIZE - 14))
    assert not overlap(own, (rect.x + 20, rect.y + 100, rect.x + 128, rect.y + 228))
    assert not overlap(own, (rect.x + rect.width - 128, rect.y + 100, rect.x + rect.width - 20, rect.y + 228))

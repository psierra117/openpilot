from types import SimpleNamespace as NS

import pytest
import raylib_nb as rl

from opendbc.car.structs import car
from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import junction_icon, no_video_icon, speed_limit_ahead
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import leaf_icon as module

Gear = car.CarState.GearShifter
WIDE, NARROW = rl.Rectangle(72, 0, 464, 240), rl.Rectangle(0, 0, 275, 240)


class FakeSM(dict):
  alive = {"longitudinalPlanSP": True, "carStateSP": True}


def draw(monkeypatch, frames=60, hidden=False, hypermiling=True, rolls=False, v=25., gear=Gear.eco, enabled=True):
  drawn = []
  monkeypatch.setattr(module.gui_app, "texture", lambda path, *size: path)
  monkeypatch.setattr(module.rl, "draw_texture_ex", lambda icon, *args: drawn.append(icon))
  monkeypatch.setattr(module, "ui_state", NS(sm=FakeSM(longitudinalPlanSP=NS(hypermiling=hypermiling), carStateSP=NS(rollsFreely=rolls),
                                                       carState=NS(vEgo=v, gearShifter=gear, leftBlindspot=False),
                                                       selfdriveState=NS(enabled=enabled)), blindspot=True))
  icon = module.LeafIcon()
  for _ in range(frames):
    icon.render(WIDE, hidden)
  assert not icon._broken
  return drawn[-1].split("/")[-1] if drawn else None


@pytest.mark.parametrize("state,expected", [
  ({}, "leaf_outline.png"), ({"rolls": True}, "leaf.png"), ({"hypermiling": False, "rolls": True}, "leaf.png"), ({"hypermiling": False}, None),
  ({"hidden": True, "rolls": True}, None), ({"rolls": True, "frames": 10}, "leaf_outline.png"),
  ({"hypermiling": False, "rolls": True, "v": 2.}, None), ({"hypermiling": False, "rolls": True, "gear": Gear.drive}, None),
  ({"hypermiling": False, "rolls": True, "enabled": False}, None)])
def test_what_it_shows(monkeypatch, state, expected):
  assert draw(monkeypatch, **state) == expected


def test_the_pictures_exist():
  for name in ("leaf", "leaf_outline"):
    with open(f"{BASEDIR}/openpilot/selfdrive/assets/icons_mici/onroad/{name}.png", "rb") as f:
      assert f.read(8) == b"\x89PNG\r\n\x1a\n"


def box(center, width, height):
  return center[0] - width / 2, center[1] - height / 2, center[0] + width / 2, center[1] + height / 2


def overlap(a, b):
  return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


@pytest.mark.parametrize("rect", [WIDE, NARROW])
@pytest.mark.parametrize("blind_spot", [False, True])
def test_it_covers_nothing(rect, blind_spot):
  leaf = box(module.position(rect, blind_spot), module.SIZE - 14, module.SIZE - 14)  # without its shadow
  assert not overlap(leaf, box(no_video_icon.position(rect), *no_video_icon.SIZE))
  assert not overlap(leaf, box(junction_icon.position(rect), junction_icon.SIZE, junction_icon.SIZE))
  sign_y = rect.y + speed_limit_ahead.MARGIN + speed_limit_ahead.RADIUS
  assert leaf[1] >= sign_y + speed_limit_ahead.RADIUS - 7 + speed_limit_ahead.RES_SIZE[1]
  if blind_spot:
    assert not overlap(leaf, (rect.x + 20, rect.y + 100, rect.x + 128, rect.y + 228))

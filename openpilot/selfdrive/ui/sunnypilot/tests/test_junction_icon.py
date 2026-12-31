from types import SimpleNamespace

import raylib_nb as rl

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import junction_icon as module
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import no_video_icon, speed_limit_ahead


class FakeSM(dict):
  alive = {"longitudinalPlanSP": True}


def test_only_while_it_slows_down(monkeypatch):
  drawn = []
  monkeypatch.setattr(module.gui_app, "texture", lambda path, *size: path)
  monkeypatch.setattr(module.rl, "draw_texture_ex", lambda *args: drawn.append(args))
  icon = module.JunctionIcon()
  for active in (False, True):
    sm = FakeSM(longitudinalPlanSP=SimpleNamespace(junction=SimpleNamespace(active=active)))
    monkeypatch.setattr(module, "ui_state", SimpleNamespace(sm=sm))
    for _ in range(30):
      icon.render(rl.Rectangle(0, 0, 536, 240), False)
    assert bool(drawn) == active and not icon._broken


def test_the_picture_exists():
  with open(f"{BASEDIR}/openpilot/selfdrive/assets/icons_mici/onroad/junction.png", "rb") as f:
    assert f.read(8) == b"\x89PNG\r\n\x1a\n"


def test_it_covers_nothing():
  half = module.SIZE / 2
  x, y = module.position(rl.Rectangle(72, 0, 464, 240))
  other, _ = no_video_icon.position(rl.Rectangle(72, 0, 464, 240))
  three_signs = 72 + speed_limit_ahead.MARGIN + 6 * speed_limit_ahead.RADIUS + 2 * speed_limit_ahead.NEXT_GAP
  assert x - half >= three_signs and x + half <= other - no_video_icon.SIZE[0] / 2 + 5 and y - half >= 0
  x, y = module.position(rl.Rectangle(0, 0, 275, 240))
  assert y - half >= no_video_icon.LEFT_Y + 20 and y + half <= 240

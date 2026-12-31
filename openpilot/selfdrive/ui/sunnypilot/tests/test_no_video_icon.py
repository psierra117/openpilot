import pytest
import raylib_nb as rl

from openpilot.common.basedir import BASEDIR
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import no_video_icon as module
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import speed_limit_ahead


@pytest.fixture
def drawn(monkeypatch):
  calls = []
  monkeypatch.setattr(module.gui_app, "texture", lambda path, *size: path)
  monkeypatch.setattr(module.rl, "draw_texture_ex", lambda *args: calls.append(args))
  return calls


def frames(icon, monkeypatch, area, hidden=False, n=30):
  monkeypatch.setattr(module, "in_area", lambda: area)
  icon._next_check = 0.
  for _ in range(n):
    icon.render(rl.Rectangle(0, 0, 536, 240), hidden)


def test_only_in_an_area(monkeypatch, drawn):
  icon = module.NoVideoIcon()
  frames(icon, monkeypatch, False)
  assert not drawn
  frames(icon, monkeypatch, True)
  assert drawn and not icon._broken
  frames(icon, monkeypatch, True, hidden=True, n=200)
  drawn.clear()
  frames(icon, monkeypatch, True, hidden=True)
  assert not drawn


def test_the_picture_exists():
  with open(f"{BASEDIR}/openpilot/selfdrive/assets/icons_mici/onroad/no_video.png", "rb") as f:
    assert f.read(8) == b"\x89PNG\r\n\x1a\n"


def test_it_covers_nothing():
  half_width, half_height = module.SIZE[0] / 2, module.SIZE[1] / 2
  x, y = module.position(rl.Rectangle(72, 0, 464, 240))
  three_signs = 72 + speed_limit_ahead.MARGIN + 6 * speed_limit_ahead.RADIUS + 2 * speed_limit_ahead.NEXT_GAP
  assert x - half_width > three_signs and x + half_width <= 536 - 42 and 0 <= y - half_height and y + half_height <= 100  # ball, blind spot
  x, y = module.position(rl.Rectangle(0, 0, 275, 240))  # beside the navigation
  assert x == 52 and y - half_height >= speed_limit_ahead.MARGIN + speed_limit_ahead.RADIUS + 70 + 12  # Traffic Sign Recognition's small eye


def test_an_error_turns_it_off(monkeypatch, drawn):
  icon = module.NoVideoIcon()
  monkeypatch.setattr(module, "in_area", lambda: 1 / 0)
  icon.render(rl.Rectangle(0, 0, 536, 240), False)
  assert icon._broken

"""A red shield below the Traffic Sign Recognition's eye: no video is recorded, because of a military site or an airport"""
import time

import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.secure_areas import in_area
from openpilot.system.ui.lib.application import gui_app

CENTER_X, TOP = 52, 102  # below the eye and the speed limit signs in the same place
WIDTH, HEIGHT = 40, 46
RED = (215, 38, 38)
CHECK_S = 0.5
# the right half from the top to the tip, in halves of the width and in heights
OUTLINE = ((0., 0.), (0.45, 0.09), (1., 0.13), (1., 0.45), (0.86, 0.66), (0.55, 0.85), (0., 1.))


def shield(x: float, top: float, scale: float) -> list[rl.Vector2]:
  """Counterclockwise around its center, as raylib needs it"""
  width, height = WIDTH / 2 * scale, HEIGHT * scale
  top += (HEIGHT - height) / 2
  left = [(-px, py) for px, py in OUTLINE]
  right = list(reversed(OUTLINE[1:-1]))
  points = [*left, *right, left[0]]
  return [rl.Vector2(x, top + height * 0.45), *(rl.Vector2(x + px * width, top + py * height) for px, py in points)]


class SecureAreaShield:
  """Never takes the screen down: any error turns it off (logged once)"""
  def __init__(self):
    self._broken = False
    self._shown = False
    self._next_check = 0.
    self._alpha = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)

  def render(self, rect: rl.Rectangle, hidden: bool) -> None:
    if self._broken:
      return
    try:
      self._render(rect, hidden)
    except Exception:
      self._broken = True
      cloudlog.exception("secure area shield: turned off after an error")

  def _render(self, rect: rl.Rectangle, hidden: bool) -> None:
    now = time.monotonic()
    if now >= self._next_check:
      self._next_check, self._shown = now + CHECK_S, in_area()
    alpha = self._alpha.update(self._shown and not hidden)
    if alpha < 1e-2:
      return
    for scale, color in ((1., (255, 255, 255)), (0.84, RED)):
      points = shield(rect.x + CENTER_X, rect.y + TOP, scale)
      rl.draw_triangle_fan(points, len(points), rl.Color(*color, int(255 * 0.95 * alpha)))

"""A red "video off" icon at the top right: no video is recorded, because of a military site or an airport"""
import time

import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.secure_areas import in_area
from openpilot.system.ui.lib.application import gui_app

FROM_RIGHT, TOP_Y = 78, 52  # its center: level with the speed limit signs, next to the confidence ball, above the blind spot icon
LEFT_X, LEFT_Y = 52, 160  # beside the navigation there's no room for that: below the speed limit sign and the small eye under it
MIN_WIDTH = 400
SIZE = (60, 48)  # with its shadow
RED = (255, 60, 60)
OPACITY = 0.8
CHECK_S = 0.5


def position(rect: rl.Rectangle) -> tuple[float, float]:
  if rect.width < MIN_WIDTH:
    return rect.x + LEFT_X, rect.y + LEFT_Y
  return rect.x + rect.width - FROM_RIGHT, rect.y + TOP_Y


class NoVideoIcon:
  """Never takes the screen down: any error turns it off (logged once)"""
  def __init__(self):
    self._broken = False
    self._shown = False
    self._next_check = 0.
    self._icon: rl.Texture | None = None
    self._alpha = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)

  def render(self, rect: rl.Rectangle, hidden: bool) -> None:
    if self._broken:
      return
    try:
      self._render(rect, hidden)
    except Exception:
      self._broken = True
      cloudlog.exception("no video icon: turned off after an error")

  def _render(self, rect: rl.Rectangle, hidden: bool) -> None:
    now = time.monotonic()
    if now >= self._next_check:
      self._next_check, self._shown = now + CHECK_S, in_area()
    alpha = self._alpha.update(self._shown and not hidden)
    if alpha < 1e-2:
      return
    if self._icon is None:
      self._icon = gui_app.texture("icons_mici/onroad/no_video.png", *SIZE)
    x, y = position(rect)
    # the color only tints the white symbol, its shadow stays black
    rl.draw_texture_ex(self._icon, rl.Vector2(x - SIZE[0] / 2, y - SIZE[1] / 2), 0., 1.,
                       rl.Color(*RED, int(255 * OPACITY * alpha)))

"""A junction sign at the top right while the car slows down for a junction (JunctionSlowDown)"""
import raylib_nb as rl

from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import no_video_icon
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app

SIZE = 56  # with its shadow
BESIDE = 58  # left of the "video off" icon, below it beside the navigation
OPACITY = 0.9


def position(rect: rl.Rectangle) -> tuple[float, float]:
  x, y = no_video_icon.position(rect)
  return (x, y + BESIDE - 8) if rect.width < no_video_icon.MIN_WIDTH else (x - BESIDE, y)


class JunctionIcon:
  """Never takes the screen down: any error turns it off (logged once)"""
  def __init__(self):
    self._broken = False
    self._icon: rl.Texture | None = None
    self._alpha = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)

  def render(self, rect: rl.Rectangle, hidden: bool) -> None:
    if self._broken:
      return
    try:
      self._render(rect, hidden)
    except Exception:
      self._broken = True
      cloudlog.exception("junction icon: turned off after an error")

  def _render(self, rect: rl.Rectangle, hidden: bool) -> None:
    sm = ui_state.sm
    alpha = self._alpha.update(sm.alive["longitudinalPlanSP"] and sm["longitudinalPlanSP"].junction.active and not hidden)
    if alpha < 1e-2:
      return
    if self._icon is None:
      self._icon = gui_app.texture("icons_mici/onroad/junction.png", SIZE, SIZE)
    x, y = position(rect)
    rl.draw_texture_ex(self._icon, rl.Vector2(x - SIZE / 2, y - SIZE / 2), 0., 1., rl.Color(255, 255, 255, int(255 * OPACITY * alpha)))

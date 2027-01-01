"""Two cars with an exclamation mark between them and "Increase Distance": the car ahead is too close (DistanceWarning)

It's not an alert, so it can't cover one: it's hidden while any alert is shown.
"""
import raylib_nb as rl

from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import no_video_icon
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

MIN_SPEED = (60 * CV.KPH_TO_MS, 55 * CV.KPH_TO_MS)  # above the first it starts, below the second it ends
TOO_CLOSE = (0.9, 1.)  # s, below the first it starts, above the second it ends
AFTER_S = 3.
BRAKING = -0.5  # m/s², the distance is already growing
LOST_S = 0.5  # the car ahead may be missing for a moment
TEXT = ("Increase", "Distance")
FONT_SIZE = 30
LINE = 30
SIZE = (132, 44)  # with its shadow
CENTER_Y = 120
CENTER_X = 258  # between the leaf beside the left blind spot icon and the right one
CENTER_X_NARROW = 160  # beside the navigation: right of the "video off" icon
OPACITY = 0.9


def box(rect: rl.Rectangle) -> tuple[float, float, float, float]:
  """Left, top, width and height of icon and text"""
  x = CENTER_X_NARROW if rect.width < no_video_icon.MIN_WIDTH else CENTER_X
  return rect.x + x - SIZE[0] / 2, rect.y + CENTER_Y - SIZE[1] / 2, SIZE[0], SIZE[1] + len(TEXT) * LINE


class TooClose:
  def __init__(self, dt: float):
    self._dt = dt
    self.reset()

  def reset(self) -> None:
    self._close_s = self._lost_s = 0.
    self.active = False

  def update(self, CS, lead) -> bool:
    v = CS.vEgo
    if v < MIN_SPEED[self.active] or CS.brakePressed or CS.aEgo < BRAKING:
      close = False
    elif not lead.present:
      self._lost_s += self._dt
      close = self._close_s > 0. and self._lost_s <= LOST_S
    else:
      self._lost_s = 0.
      close = lead.dRel < TOO_CLOSE[self.active] * v
    self._close_s = self._close_s + self._dt if close else 0.
    self.active = self._close_s >= AFTER_S
    return self.active


class DistanceWarning:
  """Never takes the screen down: any error turns it off (logged once)"""
  def __init__(self):
    self._broken = False
    self._icon: rl.Texture | None = None
    self._too_close = TooClose(1 / gui_app.target_fps)
    self._alpha = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)

  def render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    if self._broken:
      return
    try:
      self._render(rect, hidden, draw_text)
    except Exception:
      self._broken = True
      cloudlog.exception("distance warning: turned off after an error")

  def _render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    sm = ui_state.sm
    usable = ui_state.distance_warning and sm.alive["radarState"] and sm.alive["carState"]
    if not usable:
      self._too_close.reset()
    shown = usable and self._too_close.update(sm["carState"], sm["radarState"].leadOne)
    if hidden:
      self._alpha.x = 0.  # at once, an alert needs the room
      return
    alpha = self._alpha.update(shown)
    if alpha < 1e-2:
      return
    if self._icon is None:
      self._icon = gui_app.texture("icons_mici/onroad/too_close.png", *SIZE)
    x, y, width, _ = box(rect)
    rl.draw_texture_ex(self._icon, rl.Vector2(x, y), 0., 1., rl.Color(255, 255, 255, int(255 * OPACITY * alpha)))
    font = gui_app.font(FontWeight.SEMI_BOLD)
    for i, line in enumerate(TEXT):
      size = measure_text_cached(font, line, FONT_SIZE)
      draw_text(font, line, rl.Vector2(x + (width - size.x) / 2, y + SIZE[1] + i * LINE), FONT_SIZE, alpha, rect)

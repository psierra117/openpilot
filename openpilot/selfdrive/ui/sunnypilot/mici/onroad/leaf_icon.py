"""A green leaf below the speed limit sign, for "Hypermiling in E" and "Coast in E"

The outline: hypermiling is active. Filled: the car rolls with the clutch open, as the gearbox reports it.
"""
import raylib_nb as rl

from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.sunnypilot.mici.onroad import no_video_icon
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.speed_limit_ahead import MARGIN, RADIUS
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import gui_app

SIZE = 56  # with its shadow
BELOW = 74  # from the center of the sign
BESIDE_X = 160
OPACITY = 0.9
MIN_SPEED = 20 * CV.KPH_TO_MS  # the clutch is open as well when the car stands
ROLLS_S = 0.5  # it also opens for a moment when changing gears


def position(rect: rl.Rectangle, blind_spot: bool) -> tuple[float, float]:
  """Below the speed limit sign, or right of the blind spot icon. Beside the navigation that's also right of the other icons"""
  x = BESIDE_X if blind_spot or rect.width < no_video_icon.MIN_WIDTH else MARGIN + RADIUS
  return rect.x + x, rect.y + MARGIN + RADIUS + BELOW


class LeafIcon:
  """Never takes the screen down: any error turns it off (logged once)"""
  def __init__(self):
    self._broken = False
    self._icons: list[rl.Texture] | None = None
    self._rolls_s = 0.
    self._alphas = [FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps) for _ in range(2)]  # outline, filled

  def render(self, rect: rl.Rectangle, hidden: bool) -> None:
    if self._broken:
      return
    try:
      self._render(rect, hidden)
    except Exception:
      self._broken = True
      cloudlog.exception("leaf icon: turned off after an error")

  def _state(self) -> tuple[bool, bool]:
    sm = ui_state.sm
    hypermiling = bool(sm.alive["longitudinalPlanSP"] and sm["longitudinalPlanSP"].hypermiling)
    CS = sm["carState"]
    rolls = sm.alive["carStateSP"] and sm["carStateSP"].rollsFreely and CS.vEgo > MIN_SPEED and CS.gearShifter == car.CarState.GearShifter.eco and \
            sm["selfdriveState"].enabled
    self._rolls_s = self._rolls_s + 1 / gui_app.target_fps if rolls else 0.
    return hypermiling, self._rolls_s > ROLLS_S

  def _render(self, rect: rl.Rectangle, hidden: bool) -> None:
    hypermiling, rolls = self._state()
    alphas = [f.update(on and not hidden) for f, on in zip(self._alphas, (hypermiling and not rolls, rolls), strict=True)]
    if max(alphas) < 1e-2:
      return
    if self._icons is None:
      self._icons = [gui_app.texture(f"icons_mici/onroad/{name}.png", SIZE, SIZE) for name in ("leaf_outline", "leaf")]
    x, y = position(rect, ui_state.blindspot and ui_state.sm["carState"].leftBlindspot)
    for icon, alpha in zip(self._icons, alphas, strict=True):
      if alpha >= 1e-2:
        rl.draw_texture_ex(icon, rl.Vector2(x - SIZE / 2, y - SIZE / 2), 0., 1., rl.Color(255, 255, 255, int(255 * OPACITY * alpha)))

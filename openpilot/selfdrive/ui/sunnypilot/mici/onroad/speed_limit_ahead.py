"""
The map's next speed limit as a small road sign with the distance to it, for the comma four.
With ShowNextSpeedLimit: at the top left while the set speed isn't. While Speed Limit Assist asks to confirm a limit, its
sign is always shown, with the distance if it's still ahead.
"""
import raylib_nb as rl

from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

METER_TO_FOOT = 3.28084
FOOT_PER_MILE = 5280

RADIUS = 36
MARGIN = 16
RED = (201, 34, 49)
MAP_TIMEOUT_S = 3.0
NEAR_SIGN_M = 50.


def format_distance(meters: float, is_metric: bool) -> str:
  if is_metric:
    if meters >= 1000:
      return f"{meters / 1000:.1f} km"
    step = 10 if meters < 100 else 50
    return f"{max(step, round(meters / step) * step)} m"

  feet = meters * METER_TO_FOOT
  if feet >= 1000:
    return f"{feet / FOOT_PER_MILE:.1f} mi"
  return f"{max(50, round(feet / 50) * 50)} ft"


class UpcomingLimit:
  """The next limit and the distance to its sign, between the map's updates once a second"""
  def __init__(self):
    self.limit = 0.
    self.distance = 0.
    self._passed = False
    self._age = MAP_TIMEOUT_S

  @property
  def valid(self) -> bool:
    return self.limit > 0. and not self._passed and self._age < MAP_TIMEOUT_S

  def update(self, dt: float, v_ego: float, map_data=None) -> None:
    self.distance -= v_ego * dt
    self._age += dt
    if map_data is not None:
      limit = map_data.speedLimitAhead if map_data.speedLimitAheadValid else 0.
      if limit != self.limit:
        self._passed = False
        self.distance = map_data.speedLimitAheadDistance
      elif self.distance > NEAR_SIGN_M:  # behind the sign the map's distance grows again, until it notices
        self.distance = map_data.speedLimitAheadDistance
      self.limit, self._age = limit, 0.
    if self.distance <= 0.:
      self._passed = True


class SpeedLimitAheadSign:
  """Never takes the screen down: any error turns the sign off (logged once)"""
  def __init__(self):
    self._broken = False
    self._upcoming = UpcomingLimit()
    self._font = gui_app.font(FontWeight.BOLD)
    self._font_distance = gui_app.font(FontWeight.SEMI_BOLD)
    self._alpha_filter = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)
    self._limit_text = ""
    self._distance_text = ""

  def update(self) -> None:
    self._guard(self._update)

  def render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    self._guard(self._render, rect, hidden, draw_text)

  def _guard(self, func, *args) -> None:
    if self._broken:
      return
    try:
      func(*args)
    except Exception:
      self._broken = True
      cloudlog.exception("speed limit ahead sign: turned off after an error")

  def _update(self) -> None:
    sm = ui_state.sm
    self._upcoming.update(rl.get_frame_time(), sm["carState"].vEgo, sm["liveMapDataSP"] if sm.updated["liveMapDataSP"] else None)

  def _render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    asking = ui_state.sm["selfdriveState"].alertType.startswith("speedLimitPreActive/")
    hidden = hidden and not asking
    limit, ahead = self._upcoming.limit, self._upcoming.valid
    show = ui_state.show_next_speed_limit and ahead
    if asking:
      limit = ui_state.sm["longitudinalPlanSP"].speedLimit.resolver.speedLimitLast
      ahead = ahead and abs(limit - self._upcoming.limit) < 0.1
      show = limit > 0.
    alpha = self._alpha_filter.update(show and not hidden)
    if show:
      self._limit_text = str(round(limit * (CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH)))
      self._distance_text = format_distance(self._upcoming.distance, ui_state.is_metric) if ahead else ""
    if alpha < 1e-2 or not self._limit_text:
      return

    opacity = int(255 * 0.95 * alpha)
    center = rl.Vector2(rect.x + MARGIN + RADIUS, rect.y + MARGIN + RADIUS)
    if ui_state.is_metric:
      rl.draw_circle_v(center, RADIUS, rl.Color(*RED, opacity))
      rl.draw_circle_v(center, RADIUS * 0.78, rl.Color(255, 255, 255, opacity))
      size = 26 if len(self._limit_text) >= 3 else 36
    else:
      box = rl.Rectangle(center.x - RADIUS * 0.85, center.y - RADIUS, RADIUS * 1.7, RADIUS * 2)
      rl.draw_rectangle_rounded(box, 0.25, 8, rl.Color(255, 255, 255, opacity))
      rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(box.x + 5, box.y + 5, box.width - 10, box.height - 10), 0.2, 8, 2, rl.Color(0, 0, 0, opacity))
      size = 34

    text = measure_text_cached(self._font, self._limit_text, size)
    rl.draw_text_ex(self._font, self._limit_text, rl.Vector2(center.x - text.x / 2, center.y - text.y / 2), size, 0, rl.Color(0, 0, 0, opacity))
    if self._distance_text:
      draw_text(self._font_distance, self._distance_text, rl.Vector2(center.x + RADIUS + 12, center.y - 24), 40, alpha, rect)

"""
Speed limits as small road signs at the top left of the comma four, while the set speed isn't shown there.
The current limit, as long as one is known and the Speed Limit mode isn't off. With a glow while Speed Limit Assist drives with
it: green at about the limit, yellow above it, red when the driver should brake, blue while the car speeds up to it, white when
something holds it back. Without a glow it doesn't count: declined, or the driver chose another speed.
The map's next limit and the distance to it are to the right, with Predictive Speed Limits or when RESUME takes it now ("RES").
While Speed Limit Assist asks to confirm a limit, only that one is shown, with the distance if it's still ahead.
"""
import raylib_nb as rl

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

State = custom.LongitudinalPlanSP.SpeedLimit.AssistState
EarlyState = custom.LongitudinalPlanSP.SpeedLimit.EarlyState
Pace = custom.LongitudinalPlanSP.SpeedLimit.Pace
TAKEN_STATES = (State.active, State.adapting)

METER_TO_FOOT = 3.28084
FOOT_PER_MILE = 5280

RADIUS = 36
MARGIN = 16
RED = (201, 34, 49)
MAP_TIMEOUT_S = 3.0
NEAR_SIGN_M = 50.
GLOW_WIDTH, GLOW_STEPS = 14, 7
GREEN_GLOW, YELLOW_GLOW, RED_GLOW = (40, 235, 100), (255, 205, 0), (255, 25, 35)
BLUE_GLOW, WHITE_GLOW = (30, 120, 255), (255, 255, 255)
RES_SIZE = (52, 24)
NEXT_GAP = 34  # between two signs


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


def glow_color(pace) -> tuple[int, int, int]:
  return {Pace.tooFast: RED_GLOW, Pace.slowing: YELLOW_GLOW, Pace.speedingUp: BLUE_GLOW, Pace.heldBack: WHITE_GLOW}.get(getattr(pace, "raw", pace), GREEN_GLOW)


def draw_glow(center: rl.Vector2, radius: float, opacity: int, color: tuple[int, int, int]) -> None:
  for i in range(GLOW_STEPS):  # they add up towards the sign
    rl.draw_circle_v(center, radius + GLOW_WIDTH * (1 - i / GLOW_STEPS), rl.Color(*color, opacity // 4))


class TakenLimit:
  """The limit Speed Limit Assist is driving with"""
  def __init__(self):
    self.limit = 0.  # m/s, 0 if the driver chose another speed
    self.known = 0.  # the current one, also if it isn't taken
    self.pace = Pace.none
    self.early_state = EarlyState.none  # the map's next limit, before Speed Limit Assist asks about it
    self.early_limit = 0.

  def update(self, sm) -> None:
    speed_limit = sm["longitudinalPlanSP"].speedLimit
    self.limit = speed_limit.resolver.speedLimitLast if speed_limit.assist.state in TAKEN_STATES else 0.
    self.known = speed_limit.resolver.speedLimit if ui_state.speed_limit_mode else 0.
    self.pace, self.early_state, self.early_limit = speed_limit.assist.pace, speed_limit.assist.early, speed_limit.assist.earlyLimit

  def is_early(self, limit: float, state) -> bool:
    return self.early_state == state and abs(limit - self.early_limit) < 0.1

  def is_limit(self, limit: float) -> bool:
    return self.limit > 0. and abs(limit - self.limit) < 0.1


class SpeedLimitAheadSign:
  """Never takes the screen down: any error turns the sign off (logged once)"""
  def __init__(self):
    self._broken = False
    self._upcoming = UpcomingLimit()
    self._taken = TakenLimit()
    self._glow_filter = FirstOrderFilter(0., 0.15, 1 / gui_app.target_fps)
    self._next_glow_filter = FirstOrderFilter(0., 0.15, 1 / gui_app.target_fps)
    self._glow = self._next_glow = GREEN_GLOW
    self._next_filter = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)
    self._next_limit = 0.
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
    self._taken.update(sm)

  def _render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    asking = ui_state.sm["selfdriveState"].alertType.startswith("speedLimitPreActive/")
    hidden = hidden and not asking
    next_limit, next_valid = self._upcoming.limit, self._upcoming.valid
    available = next_valid and not asking and self._taken.is_early(next_limit, EarlyState.available)
    accepted = next_valid and self._taken.is_early(next_limit, EarlyState.accepted)
    show_next = next_valid and (ui_state.show_next_speed_limit or available or accepted)
    limit, distance, show = next_limit, 0., False
    if asking:
      plan = ui_state.sm["longitudinalPlanSP"].speedLimit
      limit, show = plan.resolver.speedLimitLast, plan.resolver.speedLimitLast > 0.
    elif self._taken.limit > 0. or self._taken.known > 0.:
      limit, show = self._taken.limit or self._taken.known, True
    elif show_next:
      distance, show = self._upcoming.distance, True
    if show and next_valid and abs(limit - next_limit) < 0.1:
      distance = self._upcoming.distance
    next_beside = show and not asking and show_next and distance <= 0. and abs(limit - next_limit) > 0.1

    alpha = self._alpha_filter.update(show and not hidden)
    is_next = show and not next_beside and distance > 0. and abs(limit - next_limit) < 0.1
    taken = show and not asking and self._taken.is_limit(limit)
    # while a limit is taken early, the pace is about that one, and the current one keeps its color
    if self._taken.pace != Pace.none and ((is_next and accepted) or (taken and not accepted)):
      self._glow = glow_color(self._taken.pace)
    glow = self._glow_filter.update((is_next and accepted and not asking) or taken)
    if next_beside and accepted:
      self._next_glow = glow_color(self._taken.pace)
    next_glow = self._next_glow_filter.update(next_beside and accepted)
    next_alpha = self._next_filter.update(next_beside and not hidden)
    if show:
      self._limit_text = self._format_limit(limit)
      self._distance_text = format_distance(distance, ui_state.is_metric) if distance > 0. else ""
    if next_beside:
      self._next_limit = next_limit
    if alpha < 1e-2 or not self._limit_text:
      return

    center = rl.Vector2(rect.x + MARGIN + RADIUS, rect.y + MARGIN + RADIUS)
    self._draw_sign(center, self._limit_text, alpha, glow, self._glow)
    if is_next and available:
      self._draw_res(center, alpha)
    if self._distance_text:
      draw_text(self._font_distance, self._distance_text, rl.Vector2(center.x + RADIUS + 18, center.y - 24), 40, alpha, rect)
    if next_alpha > 1e-2:
      center = rl.Vector2(center.x + 2 * RADIUS + NEXT_GAP, center.y)
      self._draw_sign(center, self._format_limit(self._next_limit), min(alpha, next_alpha), next_glow, self._next_glow)
      if next_beside and available:
        self._draw_res(center, min(alpha, next_alpha))
      draw_text(self._font_distance, format_distance(self._upcoming.distance, ui_state.is_metric), rl.Vector2(center.x + RADIUS + 18, center.y - 24), 40,
                min(alpha, next_alpha), rect)

  @staticmethod
  def _format_limit(limit: float) -> str:
    return str(round(limit * (CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH)))

  def _draw_sign(self, center: rl.Vector2, limit: str, alpha: float, glow: float, glow_color: tuple[int, int, int]) -> None:
    opacity = int(255 * 0.95 * alpha)
    if glow > 1e-2:
      draw_glow(center, RADIUS, int(opacity * glow), glow_color)
    if ui_state.is_metric:
      rl.draw_circle_v(center, RADIUS, rl.Color(*RED, opacity))
      rl.draw_circle_v(center, RADIUS * 0.78, rl.Color(255, 255, 255, opacity))
      size = 26 if len(limit) >= 3 else 36
    else:
      box = rl.Rectangle(center.x - RADIUS * 0.85, center.y - RADIUS, RADIUS * 1.7, RADIUS * 2)
      rl.draw_rectangle_rounded(box, 0.25, 8, rl.Color(255, 255, 255, opacity))
      rl.draw_rectangle_rounded_lines_ex(rl.Rectangle(box.x + 5, box.y + 5, box.width - 10, box.height - 10), 0.2, 8, 2, rl.Color(0, 0, 0, opacity))
      size = 34
    text = measure_text_cached(self._font, limit, size)
    rl.draw_text_ex(self._font, limit, rl.Vector2(center.x - text.x / 2, center.y - text.y / 2), size, 0, rl.Color(0, 0, 0, opacity))

  def _draw_res(self, center: rl.Vector2, alpha: float) -> None:
    """RESUME takes this limit now"""
    opacity = int(255 * 0.95 * alpha)
    box = rl.Rectangle(center.x - RES_SIZE[0] / 2, center.y + RADIUS - 7, *RES_SIZE)
    rl.draw_rectangle_rounded(box, 1., 8, rl.Color(0, 0, 0, opacity))
    rl.draw_rectangle_rounded_lines_ex(box, 1., 8, 2, rl.Color(255, 255, 255, opacity))
    text = measure_text_cached(self._font, "RES", 19)
    rl.draw_text_ex(self._font, "RES", rl.Vector2(center.x - text.x / 2, box.y + (box.height - text.y) / 2), 19, 0, rl.Color(255, 255, 255, opacity))

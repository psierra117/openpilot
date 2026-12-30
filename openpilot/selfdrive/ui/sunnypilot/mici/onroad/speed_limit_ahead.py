"""
The map's next speed limit as a small road sign with the distance to it, for the comma four.
A limit Speed Limit Assist has taken over is shown with a glow: green, yellow while the car is still too fast, red when the
driver should brake. It stays for a few seconds once the car is slow enough. "RES" on the map's next limit: RESUME takes it now.
With ShowNextSpeedLimit: at the top left while the set speed isn't. While Speed Limit Assist asks to confirm a limit, its
sign is always shown, with the distance if it's still ahead.
"""
import time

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
TAKEN_S = 5.
GLOW_WIDTH, GLOW_STEPS = 14, 7
GREEN_GLOW, YELLOW_GLOW, RED_GLOW = (40, 235, 100), (255, 205, 0), (255, 25, 35)
RES_SIZE = (52, 24)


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
  return RED_GLOW if pace == Pace.tooFast else YELLOW_GLOW if pace == Pace.slowing else GREEN_GLOW


def draw_glow(center: rl.Vector2, radius: float, opacity: int, color: tuple[int, int, int]) -> None:
  for i in range(GLOW_STEPS):  # they add up towards the sign
    rl.draw_circle_v(center, radius + GLOW_WIDTH * (1 - i / GLOW_STEPS), rl.Color(*color, opacity // 4))


class TakenLimit:
  """The limit Speed Limit Assist is driving with"""
  def __init__(self):
    self.limit = 0.  # m/s, 0 if the driver chose another speed
    self.pace = Pace.none
    self.early_state = EarlyState.none  # the map's next limit, before Speed Limit Assist asks about it
    self.early_limit = 0.
    self._until = 0.
    self._event = False
    self._limit_shown = 0.

  def update(self, sm, now: float) -> None:
    speed_limit = sm["longitudinalPlanSP"].speedLimit
    self.limit = speed_limit.resolver.speedLimitLast if speed_limit.assist.state in TAKEN_STATES else 0.
    event = sm["selfdriveState"].alertType.startswith(("speedLimitActive/", "speedLimitChanged/"))
    self.pace, self.early_state, self.early_limit = speed_limit.assist.pace, speed_limit.assist.early, speed_limit.assist.earlyLimit
    if event and (not self._event or self.limit != self._limit_shown):
      self._until, self._limit_shown = now + TAKEN_S, self.limit
    self._event = event
    if self.limit > 0. and self.early_state != EarlyState.accepted and self.pace in (Pace.slowing, Pace.tooFast):
      self._until, self._limit_shown = now + TAKEN_S, self.limit  # until the car is slow enough, and then green for a moment
    if self.limit <= 0.:
      self._until = 0.

  def new(self, now: float) -> bool:
    return now < self._until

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
    self._glow = GREEN_GLOW
    self._glow_filter = FirstOrderFilter(0., 0.15, 1 / gui_app.target_fps)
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
    self._taken.update(sm, time.monotonic())

  def _render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    asking = ui_state.sm["selfdriveState"].alertType.startswith("speedLimitPreActive/")
    hidden = hidden and not asking
    limit, ahead = self._upcoming.limit, self._upcoming.valid
    available = ahead and not asking and self._taken.is_early(limit, EarlyState.available)
    accepted = ahead and not asking and self._taken.is_early(limit, EarlyState.accepted)
    show = ahead and (ui_state.show_next_speed_limit or available or accepted)
    if self._taken.new(time.monotonic()) and not asking and not accepted:
      available = False
      limit, show = self._taken.limit, True
      ahead = ahead and abs(limit - self._upcoming.limit) < 0.1
    if asking:
      limit = ui_state.sm["longitudinalPlanSP"].speedLimit.resolver.speedLimitLast
      ahead = ahead and abs(limit - self._upcoming.limit) < 0.1
      show = limit > 0.
    alpha = self._alpha_filter.update(show and not hidden)
    taken = show and not asking and (accepted or self._taken.is_limit(limit))
    if taken:
      self._glow = glow_color(self._taken.pace)
    glow = self._glow_filter.update(taken)
    if show:
      self._limit_text = str(round(limit * (CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH)))
      self._distance_text = format_distance(self._upcoming.distance, ui_state.is_metric) if ahead else ""
    if alpha < 1e-2 or not self._limit_text:
      return

    opacity = int(255 * 0.95 * alpha)
    center = rl.Vector2(rect.x + MARGIN + RADIUS, rect.y + MARGIN + RADIUS)
    if glow > 1e-2:
      draw_glow(center, RADIUS, int(opacity * glow), self._glow)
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
      draw_text(self._font_distance, self._distance_text, rl.Vector2(center.x + RADIUS + 18, center.y - 24), 40, alpha, rect)
    if available:
      self._draw_res(center, alpha)

  def _draw_res(self, center: rl.Vector2, alpha: float) -> None:
    """RESUME takes this limit now"""
    opacity = int(255 * 0.95 * alpha)
    box = rl.Rectangle(center.x - RES_SIZE[0] / 2, center.y + RADIUS - 7, *RES_SIZE)
    rl.draw_rectangle_rounded(box, 1., 8, rl.Color(0, 0, 0, opacity))
    rl.draw_rectangle_rounded_lines_ex(box, 1., 8, 2, rl.Color(255, 255, 255, opacity))
    text = measure_text_cached(self._font, "RES", 19)
    rl.draw_text_ex(self._font, "RES", rl.Vector2(center.x - text.x / 2, box.y + (box.height - text.y) / 2), 19, 0, rl.Color(255, 255, 255, opacity))

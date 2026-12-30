"""
The map's next speed limit as a small road sign with the distance to it, for the comma four.
With ShowNextSpeedLimit: at the top left while the set speed isn't. While Speed Limit Assist asks to confirm a limit, its
sign is always shown, with the distance if it's still ahead.
A limit Speed Limit Assist has taken over is shown with a glow: green, yellow while the car is still too fast, red when the
driver should brake. It stays for a few seconds at least once the car is slow enough. "RES" on the map's next limit: RESUME takes it now.
With TrafficSignRecognition: also each limit the camera reads, until it ends or for about the distance to the next sign. The
map's next limit is then to the right of it. A clock: only at times, a drop: when wet, an arrow with m: for a certain
distance, a question mark: the supplementary sign wasn't clear. A small eye or map says where a limit comes from. While
there's no sign, an eye says that it's looking for signs: white if it only shows them, green if they are offered to Speed
Limit Assist.
"""
import json
import math
import re
import time

import raylib_nb as rl

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.tsr import SERVICE as TSR_SERVICE, Mode as TsrMode
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode as SpeedLimitMode
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

Source = custom.LongitudinalPlanSP.SpeedLimit.Source
State = custom.LongitudinalPlanSP.SpeedLimit.AssistState
EarlyState = custom.LongitudinalPlanSP.SpeedLimit.EarlyState
Pace = custom.LongitudinalPlanSP.SpeedLimit.Pace
TAKEN_STATES = (State.active, State.adapting)

METER_TO_FOOT = 3.28084
FOOT_PER_MILE = 5280

RADIUS = 36
MARGIN = 16
BADGE = 17
RED = (201, 34, 49)
MAP_TIMEOUT_S = 3.0
NEAR_SIGN_M = 50.
TAKEN_S = 5.
GLOW_WIDTH, GLOW_STEPS = 14, 7
GREEN_GLOW, YELLOW_GLOW, RED_GLOW = (40, 235, 100), (255, 205, 0), (255, 25, 35)
RES_SIZE = (52, 24)
# signs are repeated every 390 to 560 m on motorways and 400 to 760 m on country roads (measured)
HOLD_MOTORWAY_M, HOLD_COUNTRY_M, HOLD_TOWN_M = 700., 800., 300.
TOWN_LIMIT = 50
MOTORWAY = re.compile(r"A ?\d")
TURN = math.radians(45.)  # onto another road: the sign was for the old one
CAMERA_SIGN_S, CAMERA_NEXT_S = 8., 4.  # shorter if another one is waiting
CAMERA_OLD_S = 12.
EYE_SIZE = (48, 34)
SOURCE_EYE_SIZE = (34, 24)
NEXT_GAP = 34  # between two signs
EYE_TIMEOUT_S = 2.  # it sends a message after each picture
EYE_OPACITY = 0.6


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


def condition(sign: dict) -> str:
  """What to draw next to the limit"""
  if sign.get("distance", 0) < 0:
    return next((k for k in ("time", "wet") if sign.get(k)), "uncertain")
  return next((k for k in ("time", "wet", "uncertain", "has_length") if sign.get(k)), "")


def hold_m(sign: dict, road: str) -> float:
  hold = HOLD_MOTORWAY_M if MOTORWAY.match(road) else HOLD_TOWN_M if sign["limit"] <= TOWN_LIMIT else HOLD_COUNTRY_M
  return min(hold, 1.1 * sign["length"] + 30.) if sign.get("length") else hold


class CameraSigns:
  """The limits Traffic Sign Recognition read. Each stays until another sign, its end, or the driven distance"""
  def __init__(self):
    self.signs: dict[int, dict] = {}
    self._waiting: list[dict] = []
    self._shown: dict | None = None
    self._second: dict | None = None  # below the shown one, only valid at times
    self._since = 0.
    self._driven = self._turned = 0.
    self._road = self._sign_road = ""
    self._last_id = 0

  def receive(self, raw: bytes, now: float) -> None:
    for sign in json.loads(raw).get("signs", []):
      if sign["id"] <= self._last_id:
        continue
      self._last_id = sign["id"]
      self.signs[sign["id"]] = sign
      if sign["other_lane"] or sign.get("implausible") or now - sign["id"] / 1e3 >= CAMERA_OLD_S:
        continue
      if sign["kind"] == "limit":
        self._waiting.append(sign)
      elif sign["kind"] == "end":
        self._waiting, self._shown, self._second = [], None, None
    while len(self.signs) > 20:
      del self.signs[min(self.signs)]

  def drive(self, step: float, curvature: float, road: str) -> None:
    self._road = road or self._road
    self._driven += step
    self._turned += curvature * step
    if abs(self._turned) > TURN and self._road != self._sign_road:
      self._shown = self._second = None

  def current(self, now: float) -> dict | None:
    age = now - self._since
    if self._waiting and ((self._shown is None and self._second is None) or age > CAMERA_NEXT_S):
      sign = self._waiting.pop(0)
      self._since, age = now, 0.
      if sign["second"]:
        self._second = sign
      else:
        self._shown, self._second = sign, None
        self._driven, self._turned, self._sign_road = 0., 0., self._road
    if age > CAMERA_SIGN_S:
      self._second = None
      if self._shown is not None and self._driven > hold_m(self._shown, self._road):
        self._shown = None
    return self._second or self._shown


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
    self._camera = CameraSigns()
    self._taken = TakenLimit()
    self._glow_filter = FirstOrderFilter(0., 0.15, 1 / gui_app.target_fps)
    self._next_glow_filter = FirstOrderFilter(0., 0.15, 1 / gui_app.target_fps)
    self._glow = self._next_glow = GREEN_GLOW
    self._next_filter = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)
    self._next_limit = 0.
    self._from_camera = False
    self._source_eye = None
    self._font = gui_app.font(FontWeight.BOLD)
    self._font_distance = gui_app.font(FontWeight.SEMI_BOLD)
    self._alpha_filter = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)
    self._limit_text = ""
    self._distance_text = ""
    self._condition = ""
    self._eye = None
    self._eye_filter = FirstOrderFilter(0., 0.1, 1 / gui_app.target_fps)
    self._last_picture = -EYE_TIMEOUT_S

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
    self._camera.drive(sm["carState"].vEgo * rl.get_frame_time(), sm["controlsState"].curvature, sm["liveMapDataSP"].roadName)
    if sm.updated[TSR_SERVICE]:
      self._last_picture = time.monotonic()
      self._camera.receive(bytes(sm[TSR_SERVICE]), self._last_picture)

  def _render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    now = time.monotonic()
    asking = ui_state.sm["selfdriveState"].alertType.startswith("speedLimitPreActive/")
    hidden = hidden and not asking
    next_limit, next_valid = self._upcoming.limit, self._upcoming.valid
    available = next_valid and not asking and self._taken.is_early(next_limit, EarlyState.available)
    accepted = next_valid and self._taken.is_early(next_limit, EarlyState.accepted)
    show_next = next_valid and (ui_state.show_next_speed_limit or available or accepted)
    camera_sign = self._camera.current(now)
    limit, distance, sign, from_camera, show = next_limit, 0., {}, False, False
    if asking:
      plan = ui_state.sm["longitudinalPlanSP"].speedLimit
      limit, show = plan.resolver.speedLimitLast, plan.resolver.speedLimitLast > 0.
      sign, from_camera = self._camera.signs.get(plan.camera.offerId, {}), plan.camera.offerId != 0
    elif self._taken.new(now) and not (camera_sign is not None and self._taken.is_limit(camera_sign["limit"] * CV.KPH_TO_MS)):
      limit, show = self._taken.limit, True
      from_camera = ui_state.sm["longitudinalPlanSP"].speedLimit.resolver.source == Source.car
    elif camera_sign is not None:
      limit, distance, sign, from_camera, show = camera_sign["limit"] * CV.KPH_TO_MS, camera_sign["distance"], camera_sign, True, True
    elif show_next:
      distance, show = self._upcoming.distance, True
    if show and not from_camera and next_valid and abs(limit - next_limit) < 0.1:
      distance = self._upcoming.distance
    next_beside = show and not asking and show_next and distance <= 0. and abs(limit - next_limit) > 0.1

    alpha = self._alpha_filter.update(show and not hidden)
    is_next = show and not next_beside and distance > 0. and abs(limit - next_limit) < 0.1
    taken = show and not asking and self._taken.is_limit(limit)
    if (is_next and accepted) or taken:
      # while a limit is taken early, the pace is about that one
      self._glow = glow_color(self._taken.pace if (is_next and accepted) or not accepted else Pace.reached)
    glow = self._glow_filter.update((is_next and accepted and not asking) or taken)
    if next_beside and accepted:
      self._next_glow = glow_color(self._taken.pace)
    next_glow = self._next_glow_filter.update(next_beside and accepted)
    next_alpha = self._next_filter.update(next_beside and not hidden)
    if show:
      self._limit_text = self._format_limit(limit)
      self._distance_text = format_distance(distance, ui_state.is_metric) if distance > 0. else ""
      self._condition, self._from_camera = condition(sign), from_camera
    if next_beside:
      self._next_limit = next_limit
    self._draw_eye(rect, not hidden and not show and alpha < 0.05)
    if alpha < 1e-2 or not self._limit_text:
      return

    center = rl.Vector2(rect.x + MARGIN + RADIUS, rect.y + MARGIN + RADIUS)
    self._draw_sign(center, self._limit_text, alpha, self._from_camera, glow, self._glow)
    if is_next and available:
      self._draw_res(center, alpha)
    if self._condition:
      self._draw_condition(rl.Vector2(center.x + RADIUS * 0.85, center.y + RADIUS * 0.72), int(255 * 0.95 * alpha))
    if self._distance_text:
      draw_text(self._font_distance, self._distance_text, rl.Vector2(center.x + RADIUS + 18, center.y - 24), 40, alpha, rect)
    if next_alpha > 1e-2:
      center = rl.Vector2(center.x + 2 * RADIUS + NEXT_GAP, center.y)
      self._draw_sign(center, self._format_limit(self._next_limit), min(alpha, next_alpha), False, next_glow, self._next_glow)
      if next_beside and available:
        self._draw_res(center, min(alpha, next_alpha))
      draw_text(self._font_distance, format_distance(self._upcoming.distance, ui_state.is_metric), rl.Vector2(center.x + RADIUS + 18, center.y - 24), 40,
                min(alpha, next_alpha), rect)

  @staticmethod
  def _format_limit(limit: float) -> str:
    return str(round(limit * (CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH)))

  def _draw_sign(self, center: rl.Vector2, limit: str, alpha: float, from_camera: bool, glow: float, glow_color: tuple[int, int, int]) -> None:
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
    self._draw_source(rl.Vector2(center.x - RADIUS * 0.82, center.y - RADIUS * 0.96), from_camera, opacity)

  def _draw_res(self, center: rl.Vector2, alpha: float) -> None:
    """RESUME takes this limit now"""
    opacity = int(255 * 0.95 * alpha)
    box = rl.Rectangle(center.x - RES_SIZE[0] / 2, center.y + RADIUS - 7, *RES_SIZE)
    rl.draw_rectangle_rounded(box, 1., 8, rl.Color(0, 0, 0, opacity))
    rl.draw_rectangle_rounded_lines_ex(box, 1., 8, 2, rl.Color(255, 255, 255, opacity))
    text = measure_text_cached(self._font, "RES", 19)
    rl.draw_text_ex(self._font, "RES", rl.Vector2(center.x - text.x / 2, box.y + (box.height - text.y) / 2), 19, 0, rl.Color(255, 255, 255, opacity))

  def _draw_source(self, center: rl.Vector2, from_camera: bool, opacity: int) -> None:
    """Where the limit comes from: an eye for the camera or a folded map, white with a thin shadow"""
    for offset, color in ((1.5, rl.Color(0, 0, 0, opacity // 2)), (0., rl.Color(255, 255, 255, opacity))):
      x, y = center.x + offset, center.y + offset
      if from_camera:
        if self._source_eye is None:
          self._source_eye = gui_app.texture("icons_mici/onroad/driver_monitoring/eye.png", *SOURCE_EYE_SIZE)
        rl.draw_texture_ex(self._source_eye, rl.Vector2(x - self._source_eye.width / 2, y - self._source_eye.height / 2), 0., 1., color)
        continue
      for i in range(3):  # panels with a gap between them, folded up and down
        left, fold = x - 13 + 9 * i, 2. if i % 2 else -2.
        panel = [rl.Vector2(left, y - 9 - fold), rl.Vector2(left, y + 9 - fold), rl.Vector2(left + 7.5, y + 9 + fold), rl.Vector2(left + 7.5, y - 9 + fold)]
        rl.draw_triangle_fan(panel, len(panel), color)

  def _draw_eye(self, rect: rl.Rectangle, free: bool) -> None:
    """Traffic Sign Recognition is running: not only turned on, pictures are being looked at"""
    alpha = self._eye_filter.update(free and time.monotonic() - self._last_picture < EYE_TIMEOUT_S)
    if alpha < 1e-2:
      return
    if self._eye is None:
      self._eye = gui_app.texture("icons_mici/onroad/driver_monitoring/eye.png", *EYE_SIZE)
    offered = ui_state.tsr_mode == TsrMode.assist and ui_state.speed_limit_mode == SpeedLimitMode.assist
    color = (70, 220, 110) if offered else (255, 255, 255)
    pos = rl.Vector2(rect.x + MARGIN + RADIUS - self._eye.width / 2, rect.y + MARGIN + RADIUS - self._eye.height / 2)
    rl.draw_texture_ex(self._eye, pos, 0., 1., rl.Color(*color, int(255 * EYE_OPACITY * alpha)))

  def _draw_condition(self, center: rl.Vector2, opacity: int) -> None:
    black, white = rl.Color(0, 0, 0, opacity), rl.Color(255, 255, 255, opacity)
    rl.draw_circle_v(center, BADGE, black)
    rl.draw_circle_v(center, BADGE - 2.5, white)
    if self._condition == "time":
      rl.draw_line_ex(center, rl.Vector2(center.x, center.y - 10), 3, black)
      rl.draw_line_ex(center, rl.Vector2(center.x + 7, center.y + 4), 3, black)
    elif self._condition == "wet":
      blue = rl.Color(30, 110, 220, opacity)
      rl.draw_circle_v(rl.Vector2(center.x, center.y + 3.5), 6.5, blue)
      drop = [rl.Vector2(center.x, center.y - 11), rl.Vector2(center.x - 6, center.y + 1), rl.Vector2(center.x + 6, center.y + 1)]
      rl.draw_triangle_fan(drop, len(drop), blue)
    elif self._condition == "has_length":
      x = center.x - 7
      for end in (rl.Vector2(x, center.y + 8), rl.Vector2(x - 4, center.y - 3), rl.Vector2(x + 4, center.y - 3)):
        rl.draw_line_ex(rl.Vector2(x, center.y - 8), end, 2.5, black)
      text = measure_text_cached(self._font, "m", 18)
      rl.draw_text_ex(self._font, "m", rl.Vector2(center.x + 5 - text.x / 2, center.y - text.y / 2), 18, 0, black)
    else:
      text = measure_text_cached(self._font, "?", 28)
      rl.draw_text_ex(self._font, "?", rl.Vector2(center.x - text.x / 2, center.y - text.y / 2), 28, 0, black)

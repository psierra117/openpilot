"""
The map's next speed limit as a small road sign with the distance to it, for the comma four.
With ShowNextSpeedLimit: at the top left while the set speed isn't. While Speed Limit Assist asks to confirm a limit, its
sign is always shown, with the distance if it's still ahead.
With TrafficSignRecognition: also each limit the camera reads, for a few seconds. A clock: only at times, a drop: when wet, a
question mark: the supplementary sign wasn't clear. While there's no sign, an eye says that it's looking for signs: white if
it only shows them, green if they are offered to Speed Limit Assist.
"""
import json
import time

import raylib_nb as rl

from openpilot.common.constants import CV
from openpilot.common.filter_simple import FirstOrderFilter
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.tsr import SERVICE as TSR_SERVICE, Mode as TsrMode
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode as SpeedLimitMode
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached

METER_TO_FOOT = 3.28084
FOOT_PER_MILE = 5280

RADIUS = 36
MARGIN = 16
BADGE = 17
RED = (201, 34, 49)
MAP_TIMEOUT_S = 3.0
NEAR_SIGN_M = 50.
CAMERA_SIGN_S, CAMERA_NEXT_S = 8., 4.  # shorter if another one is waiting
CAMERA_OLD_S = 12.
EYE_SIZE = (48, 34)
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
  return next((k for k in ("time", "wet", "uncertain") if sign.get(k)), "uncertain" if sign.get("distance", 0) < 0 else "")


class CameraSigns:
  """The limits Traffic Sign Recognition read, one after the other"""
  def __init__(self):
    self.signs: dict[int, dict] = {}
    self._waiting: list[dict] = []
    self._shown: dict | None = None
    self._since = 0.
    self._last_id = 0

  def receive(self, raw: bytes, now: float) -> None:
    for sign in json.loads(raw).get("signs", []):
      if sign["id"] <= self._last_id:
        continue
      self._last_id = sign["id"]
      if sign["kind"] == "limit" and not sign["other_lane"] and now - sign["id"] / 1e3 < CAMERA_OLD_S:
        self._waiting.append(sign)
      self.signs[sign["id"]] = sign
    while len(self.signs) > 20:
      del self.signs[min(self.signs)]

  def current(self, now: float) -> dict | None:
    if self._shown is not None and now - self._since > (CAMERA_NEXT_S if self._waiting else CAMERA_SIGN_S):
      self._shown = None
    if self._shown is None and self._waiting:
      self._shown, self._since = self._waiting.pop(0), now
    return self._shown


class SpeedLimitAheadSign:
  """Never takes the screen down: any error turns the sign off (logged once)"""
  def __init__(self):
    self._broken = False
    self._upcoming = UpcomingLimit()
    self._camera = CameraSigns()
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
    if sm.updated[TSR_SERVICE]:
      self._last_picture = time.monotonic()
      self._camera.receive(bytes(sm[TSR_SERVICE]), self._last_picture)

  def _render(self, rect: rl.Rectangle, hidden: bool, draw_text) -> None:
    asking = ui_state.sm["selfdriveState"].alertType.startswith("speedLimitPreActive/")
    hidden = hidden and not asking
    limit, ahead = self._upcoming.limit, self._upcoming.valid
    show = ui_state.show_next_speed_limit and ahead
    condition_shown, distance = "", self._upcoming.distance
    camera_sign = self._camera.current(time.monotonic())
    if camera_sign is not None and not asking:
      limit, show = camera_sign["limit"] * CV.KPH_TO_MS, True
      condition_shown, distance = condition(camera_sign), camera_sign["distance"]
      ahead = distance > 0
    if asking:
      plan = ui_state.sm["longitudinalPlanSP"].speedLimit
      limit = plan.resolver.speedLimitLast
      condition_shown = condition(self._camera.signs.get(plan.camera.offerId, {}))
      ahead = ahead and abs(limit - self._upcoming.limit) < 0.1
      show = limit > 0.
    alpha = self._alpha_filter.update(show and not hidden)
    if show:
      self._limit_text = str(round(limit * (CV.MS_TO_KPH if ui_state.is_metric else CV.MS_TO_MPH)))
      self._distance_text = format_distance(distance, ui_state.is_metric) if ahead else ""
      self._condition = condition_shown
    self._draw_eye(rect, not hidden and not show and alpha < 0.05)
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
    if self._condition:
      self._draw_condition(rl.Vector2(center.x + RADIUS * 0.85, center.y + RADIUS * 0.72), opacity)
    if self._distance_text:
      draw_text(self._font_distance, self._distance_text, rl.Vector2(center.x + RADIUS + 12, center.y - 24), 40, alpha, rect)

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
    else:
      text = measure_text_cached(self._font, "?", 28)
      rl.draw_text_ex(self._font, "?", rl.Vector2(center.x - text.x / 2, center.y - text.y / 2), 28, 0, black)

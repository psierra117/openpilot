"""The step of the cluster distance test in large digits, to be filmed together with the cluster. Never over an alert"""
import time

import raylib_nb as rl

from opendbc.sunnypilot.car.volkswagen.lead_display_test import VALUES, get_step, is_parked
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached


def get_lines(now_s: float) -> tuple[str, str]:
  number, active = get_step(now_s)
  return f"{number}: {VALUES[number - 1]}" if number else "no car", "pass 2, shown as active" if active else "pass 1, real status"


class LeadDisplayTestScreen:
  """Never takes the screen down: any error turns it off (logged once)"""
  def __init__(self):
    self._broken = False

  def render(self, rect: rl.Rectangle, hidden: bool) -> None:
    if self._broken or hidden or not ui_state.lead_display_test:
      return
    try:
      if is_parked(ui_state.sm["carState"]) and not ui_state.sm["selfdriveState"].enabled:
        self._render(rect)
    except Exception:
      self._broken = True
      cloudlog.exception("lead display test: turned off after an error")

  def _render(self, rect: rl.Rectangle) -> None:
    rl.draw_rectangle_rec(rect, rl.BLACK)
    value, status = get_lines(time.monotonic())  # the same clock as card's
    for text, size, y, weight in ((value, 120, 0.42, FontWeight.BOLD), (status, 36, 0.8, FontWeight.MEDIUM)):
      font = gui_app.font(weight)
      width = measure_text_cached(font, text, size)
      rl.draw_text_ex(font, text, rl.Vector2(rect.x + (rect.width - width.x) / 2, rect.y + rect.height * y - width.y / 2), size, 0, rl.WHITE)

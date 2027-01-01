"""Says that the cluster distance test is running. Never over an alert"""
import raylib_nb as rl

from opendbc.sunnypilot.car.volkswagen.lead_display_test import MAX_VALUE, START_S, is_parked
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.system.ui.lib.application import FontWeight, gui_app
from openpilot.system.ui.lib.text_measure import measure_text_cached


LINES = ("Film the cluster", f"101 to {100 + MAX_VALUE}, after {START_S:.0f} s")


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
    for text, size, y, weight in ((LINES[0], 46, 0.42, FontWeight.BOLD), (LINES[1], 36, 0.7, FontWeight.MEDIUM)):
      font = gui_app.font(weight)
      width = measure_text_cached(font, text, size)
      rl.draw_text_ex(font, text, rl.Vector2(rect.x + (rect.width - width.x) / 2, rect.y + rect.height * y - width.y / 2), size, 0, rl.WHITE)

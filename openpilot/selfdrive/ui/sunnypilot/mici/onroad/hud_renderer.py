"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import raylib_nb as rl

from openpilot.selfdrive.ui.mici.onroad.hud_renderer import HudRenderer, _draw_text
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.junction_icon import JunctionIcon
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.lead_display_test import LeadDisplayTestScreen
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.leaf_icon import LeafIcon
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.no_video_icon import NoVideoIcon
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.speed_limit_ahead import SpeedLimitAheadSign
from openpilot.selfdrive.ui.sunnypilot.onroad.blind_spot_indicators import BlindSpotIndicators
from openpilot.selfdrive.ui.ui_state import ui_state


class HudRendererSP(HudRenderer):
  def __init__(self):
    super().__init__()
    self.blind_spot_indicators = BlindSpotIndicators()
    self.speed_limit_ahead_sign = SpeedLimitAheadSign()
    self.no_video_icon = NoVideoIcon()
    self.junction_icon = JunctionIcon()
    self.leaf_icon = LeafIcon()
    self.lead_display_test = LeadDisplayTestScreen()
    self._sp_engaged: bool = False

  def _update_state(self) -> None:
    super()._update_state()
    self.blind_spot_indicators.update()
    self.speed_limit_ahead_sign.update()

    sp_engaged = ui_state.engaged
    if sp_engaged != self._sp_engaged:
      self._chestnut_fade_time = rl.get_time() if sp_engaged else 0
    self._sp_engaged = sp_engaged

  def _render(self, rect: rl.Rectangle) -> None:
    super()._render(rect)
    top_hidden = self.drawing_top_icons() or not self._can_draw_signs
    self.speed_limit_ahead_sign.render(rect, top_hidden, _draw_text)
    self.no_video_icon.render(rect, top_hidden)
    self.junction_icon.render(rect, top_hidden)
    self.leaf_icon.render(rect, top_hidden)
    self.blind_spot_indicators.render(rect)
    self.lead_display_test.render(rect, hidden=not self._can_draw_top_icons)

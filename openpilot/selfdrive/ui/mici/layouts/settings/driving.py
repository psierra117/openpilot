from openpilot.cereal import log

from openpilot.system.ui.widgets.scroller import NavScroller
from openpilot.selfdrive.ui.mici.widgets.button import BigParamControl, BigMultiParamToggle
from openpilot.system.ui.lib.application import gui_app
from openpilot.selfdrive.ui.layouts.settings.common import restart_needed_callback
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedButton
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.assist_max_speed import AssistMaxSpeedButton, AssistMaxSpeedToggle
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.traffic_sign_recognition import TrafficSignRecognitionToggle

PERSONALITY_TO_INT = log.LongitudinalPersonality.schema.enumerants


class DrivingLayoutMici(NavScroller):
  def __init__(self):
    super().__init__()

    self._personality_toggle = BigMultiParamToggle("driving personality", "LongitudinalPersonality", ["aggressive", "standard", "relaxed"],
                                                   description="Standard is recommended.\n" +
                                                               "Aggressive follows closer, with firmer gas and braking.\n" +
                                                               "Relaxed follows further back than Standard, with gentler acceleration.\n" +
                                                               "Use the steering wheel distance button on supported cars.")
    self._initial_cruise_speed = InitialCruiseSpeedButton()
    self._initial_cruise_speed.set_visible(lambda: ui_state.CP is not None and ui_state.has_longitudinal_control and not ui_state.CP.pcmCruise)
    self._speed_lock_toggle = BigParamControl("speed lock (experimental)", "GasHoldSetSpeed",
                                              description="Hold the gas for 3 seconds and let go to keep that speed, or the set speed if it's higher.\n" +
                                                          "Overrides the driving model's gentle slowing when no car is ahead.\n" +
                                                          "Only from 40 to 112 km/h (25 to 70 mph). The brake or a cruise button ends it.")
    self._assist_max_speed_toggle = AssistMaxSpeedToggle()
    self._assist_max_speed = AssistMaxSpeedButton(self._assist_max_speed_toggle)
    self._traffic_sign_recognition = TrafficSignRecognitionToggle()
    ldw_toggle = BigParamControl("lane departure warnings", "IsLdwEnabled",
                                 description="Warn when you drift across a detected lane line.\n" +
                                             "Only above 31 mph (50 km/h), with no turn signal.")
    always_on_dm_toggle = BigParamControl("always-on driver monitor", "AlwaysOnDM", description="Monitor the driver even when sunnypilot is not engaged.")
    enable_openpilot = BigParamControl("enable sunnypilot", "OpenpilotEnabledToggle", toggle_callback=restart_needed_callback,
                                       description="Enable to use sunnypilot driver assistance.\n" +
                                                   "Disable to use your car's stock driver assistance.")


    self._scroller.add_widgets([
      self._personality_toggle,
      self._initial_cruise_speed,
      self._speed_lock_toggle,
      self._assist_max_speed_toggle,
      self._assist_max_speed,
      self._traffic_sign_recognition,
      always_on_dm_toggle,
      ldw_toggle,
      enable_openpilot,
    ])

    # Toggle lists
    self._refresh_toggles = (
      ("GasHoldSetSpeed", self._speed_lock_toggle),
      ("IsLdwEnabled", ldw_toggle),
      ("AlwaysOnDM", always_on_dm_toggle),
      ("OpenpilotEnabledToggle", enable_openpilot),
    )

    enable_openpilot.set_enabled(lambda: not ui_state.engaged)
    always_on_dm_toggle.set_enabled(not ui_state.params.get_bool("AlwaysOnDMLock"))

    if ui_state.params.get_bool("ShowDebugInfo"):
      gui_app.set_show_touches(True)
      gui_app.set_show_fps(True)

    ui_state.add_engaged_transition_callback(self._update_toggles)

  def _update_state(self):
    super()._update_state()

    if ui_state.sm.updated["selfdriveState"]:
      personality = PERSONALITY_TO_INT[ui_state.sm["selfdriveState"].personality]
      if personality != ui_state.personality and ui_state.started:
        self._personality_toggle.set_value(self._personality_toggle._options[personality])
      ui_state.personality = personality

  def show_event(self):
    super().show_event()
    self._update_toggles()

  def _update_toggles(self):
    ui_state.update_params()
    self._initial_cruise_speed.refresh()
    self._assist_max_speed_toggle.refresh()
    self._assist_max_speed.refresh()
    self._traffic_sign_recognition.refresh()

    if ui_state.CP is not None:
      self._personality_toggle.set_visible(ui_state.has_longitudinal_control)
      self._speed_lock_toggle.set_visible(lambda: ui_state.has_longitudinal_control and ui_state.is_offroad())

    # Refresh toggles from params to mirror external changes
    for key, item in self._refresh_toggles:
      item.set_checked(ui_state.params.get_bool(key))

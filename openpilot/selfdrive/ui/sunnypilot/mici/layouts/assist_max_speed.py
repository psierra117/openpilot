"""Speed Limit Assist's maximum speed on the driving page, the same params as Assist Max Speed in sunnylink"""
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedPicker
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigParamControl
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.lib.multilang import tr

ENABLED_PARAM = "SpeedLimitAssistMaxSpeedEnabled"
PARAM = "SpeedLimitAssistMaxSpeed"
SPEEDS = list(range(50, 146, 5))  # mph or km/h, as in sunnylink


def get_assist_max_speed_options() -> tuple[list[int], int]:
  speed = ui_state.params.get(PARAM, return_default=True)
  return SPEEDS, min(range(len(SPEEDS)), key=lambda i: abs(SPEEDS[i] - speed))


def set_assist_max_speed(speed: int) -> None:
  if ui_state.is_offroad():  # the dial can still be open when the car is turned on
    ui_state.params.put(PARAM, speed, block=True)


def assist_selected() -> bool:
  # only while offroad, like all settings
  return ui_state.speed_limit_mode == Mode.assist and ui_state.is_offroad()


class AssistMaxSpeedToggle(BigParamControl):
  def __init__(self):
    super().__init__("assist max speed", ENABLED_PARAM,
                     description="Speed Limit Assist never raises the set speed above this speed.\n" +
                                 "You can still set a higher speed yourself.")
    self.set_visible(assist_selected)


class AssistMaxSpeedButton(BigButton):
  def __init__(self, toggle: AssistMaxSpeedToggle):
    super().__init__("assist max speed", " ", icon=gui_app.texture("icons_mici/longitudinal/speed_dial.png", 75, 64))
    self._picker = InitialCruiseSpeedPicker(self.refresh, get_assist_max_speed_options, set_assist_max_speed)
    self.set_click_callback(lambda: gui_app.push_widget(self._picker))
    self.set_visible(lambda: assist_selected() and toggle._checked)
    self.refresh()

  def _get_label_font_size(self):
    return 42

  def refresh(self):
    speeds, idx = get_assist_max_speed_options()
    self.set_value(f"{speeds[idx]} " + (tr("kph") if ui_state.is_metric else tr("mph")))

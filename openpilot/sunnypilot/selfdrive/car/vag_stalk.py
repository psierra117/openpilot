"""
MQB stock ACC buttons (VagStalkBehavior), on the stalk or the steering wheel, for openpilot's own longitudinal control only:

- SPEED +/-: large steps to the next multiple. Also while cruise is off, to preselect a speed. Hold to repeat.
  While Speed Limit Assist asks about a limit, they and SET change the speed as always, and that declines the limit.
- RESUME: +1 small step while cruise is on, or takes the limit Speed Limit Assist is asking about,
  or the map's next one when it's near. Turns cruise on with the preselected speed otherwise.
- SET: -1 small step while cruise is on, or takes the current speed if the car is much slower than the set speed.
  Turns cruise on with the current speed otherwise.
- DISTANCE +/-, with Mode.separate_distance: one driving personality further back (towards Relaxed) or closer (towards
  Aggressive), stops at the ends. Without it every distance button cycles through them, as in openpilot.

Which buttons turn cruise on is up to the car port and the panda, and isn't changed here.
"""
import math
from enum import IntEnum

from openpilot.cereal import log
from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.selfdrive.car.mqb import is_mqb

ButtonType = car.CarState.ButtonEvent.Type

PARAM = "VagStalkBehavior"
OLD_DISTANCE_PARAM = "MqbSeparateDistanceButtons"
REPEAT_FRAMES = 50  # holding a button repeats its step every 0.5 s
CAPTURE_KPH = 5.  # SET takes the current speed when the car is at least this much below the set speed
DEFAULT_SMALL, DEFAULT_LARGE = 1, 10
MIN_KPH = 30.  # like the original ACC

class Mode(IntEnum):
  off = 0
  on = 1
  separate_distance = 2  # the car has two distance buttons, + and -


LARGE_STEP = {ButtonType.accelCruise: +1, ButtonType.decelCruise: -1}
DISTANCE_STEP = {ButtonType.altButton2: +1, ButtonType.gapAdjustCruise: -1}
SMALL_STEP = {ButtonType.resumeCruise: +1, ButtonType.setCruise: -1}


def vag_stalk_enabled(CP, params) -> bool:
  return bool(is_mqb(CP.brand, CP.flags) and CP.openpilotLongitudinalControl and not CP.pcmCruise and params.get(PARAM, return_default=True) >= Mode.on)


def separate_distance_buttons_enabled(CP, params) -> bool:
  return vag_stalk_enabled(CP, params) and params.get(PARAM, return_default=True) == Mode.separate_distance


def migrate(params) -> None:
  """The separate distance buttons were a setting of their own"""
  try:
    if params.get_bool(OLD_DISTANCE_PARAM) and params.get(PARAM) == Mode.on:
      params.put(PARAM, int(Mode.separate_distance), block=True)
    params.remove(OLD_DISTANCE_PARAM)
  except Exception:
    cloudlog.exception("vag_stalk: failed to migrate the distance buttons")


def distance_button_released(CS) -> bool:
  """Any distance button. Only MQB cars send altButton2, for DISTANCE +"""
  return any(not b.pressed and b.type.raw in DISTANCE_STEP for b in CS.buttonEvents)


def step_personality(CS, personality: int) -> int | None:
  """The new driving personality if a distance button was released, also when it's already the last one"""
  steps = [DISTANCE_STEP[b.type.raw] for b in CS.buttonEvents if not b.pressed and b.type.raw in DISTANCE_STEP]
  if not steps:
    return None
  return min(max(personality + sum(steps), log.LongitudinalPersonality.aggressive), log.LongitudinalPersonality.relaxed)


def step_speed(v_kph: float, sign: int, increment: int, unit: float) -> float:
  v = round(v_kph / unit, 1)
  if increment in (5, 10) and v % increment != 0:
    return (math.ceil if sign > 0 else math.floor)(v / increment) * increment * unit
  return (v + sign * increment) * unit


class VagStalk:
  def __init__(self):
    self.button = None
    self.frames = 0
    self.enabled_at_press = False

  def reset(self) -> None:
    """The release of a held button can be missed now: don't go on repeating it"""
    self.button, self.frames = None, 0

  def _get_press(self, CS, enabled: bool):
    """The button whose step is due now: on release, or repeatedly while it's held"""
    due = None
    if self.button is not None:
      self.frames += 1
      if self.frames % REPEAT_FRAMES == 0:
        due = self.button

    for b in CS.buttonEvents:
      button = b.type.raw
      if button not in LARGE_STEP and button not in SMALL_STEP:
        continue
      if b.pressed:
        self.button, self.frames, self.enabled_at_press = button, 0, enabled
        due = None
      elif button == self.button:
        due = button if self.frames < REPEAT_FRAMES else None
        self.button = None
    return due

  def update(self, CS, enabled: bool, v_cruise_kph: float, initialized: bool, increments: tuple[int, int], unit: float, confirms_limit) -> float:
    """Returns the new set speed, not clipped yet. confirms_limit(button): this press only confirms a speed limit."""
    button = self._get_press(CS, enabled)
    if button is None:
      return v_cruise_kph

    v_ego_kph = CS.vEgo * CV.MS_TO_KPH
    small, large = increments
    if button in LARGE_STEP:
      if enabled and confirms_limit(button):
        return v_cruise_kph
      if not initialized:
        v_cruise_kph = round(v_ego_kph / unit) * unit
      v_new = step_speed(v_cruise_kph, LARGE_STEP[button], large, unit)
    else:
      # the press that turns cruise on doesn't change the speed, neither does one at a standstill
      if not (enabled and self.enabled_at_press) or CS.standstill or confirms_limit(button):
        return v_cruise_kph
      if button == ButtonType.setCruise and v_cruise_kph - v_ego_kph >= CAPTURE_KPH:
        v_new = round(v_ego_kph / unit) * unit
      else:
        v_new = step_speed(v_cruise_kph, SMALL_STEP[button], small, unit)

    # going slower while on the gas: not below the current speed
    if enabled and CS.gasPressed and button in (ButtonType.decelCruise, ButtonType.setCruise):
      v_new = max(v_new, v_ego_kph)
    return v_new

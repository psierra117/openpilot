"""
"Gear Selector Modes" (MqbPersonalityFromGear). The manual gate also pauses the steering then, see mads.py.

The gear selector's driving program decides the driving personality: E Relaxed, D Standard, S Aggressive.
The distance buttons then only change the following distance (MqbFollowDistance), which is kept when the program changes.
For MQB cars with openpilot's own longitudinal control. In the manual gate the last personality stays.
"""
from opendbc.car.structs import car
from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.sunnypilot.selfdrive.car.mqb import is_mqb
from openpilot.sunnypilot.selfdrive.car.vag_stalk import distance_button_released, step_personality

GearShifter = car.CarState.GearShifter
Personality = log.LongitudinalPersonality

PARAM = "MqbPersonalityFromGear"
DISTANCE_PARAM = "MqbFollowDistance"
PERSONALITY = {GearShifter.eco: Personality.relaxed, GearShifter.drive: Personality.standard, GearShifter.sport: Personality.aggressive}
DISTANCE_S = ("1.25", "1.45", "1.75")  # get_T_FOLLOW, aggressive to relaxed


def personality_from_gear_enabled(CP, params: Params) -> bool:
  return bool(is_mqb(CP.brand, CP.flags) and CP.openpilotLongitudinalControl and params.get_bool(PARAM))


def get_personality(CS) -> int | None:
  return PERSONALITY.get(CS.gearShifter.raw)


def step_distance(CS, distance: int, separate_buttons: bool) -> int | None:
  """The new following distance if a distance button was released. It's numbered like the driving personalities"""
  if separate_buttons:
    return step_personality(CS, distance)
  return (distance - 1) % len(DISTANCE_S) if distance_button_released(CS) else None


def distance_index(sm) -> int:
  """The driving personality whose following distance counts"""
  return sm['selfdriveStateSP'].followDistance - 1 if sm['selfdriveStateSP'].followDistance > 0 else sm['selfdriveState'].personality.raw

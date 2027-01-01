"""
Finds out how the instrument cluster shows the distance to the car ahead (ACC_Abstandsindex in ACC_02), for MQB cars

While the car is parked it goes through the values, first with the real cruise status, then with cruise shown as active.
Only the display message changes, nothing that accelerates or brakes. The set speed in the cluster is 100 + the step's number.
"""
from opendbc.car.structs import car
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP

STEP_S = 2.
PAUSE_STEPS = 2  # without a car, at the start of each pass
VALUES = (*range(1, 21), 24, 32, 48, 64, 128, 256, 512, 768, 1021)
PASS_STEPS = PAUSE_STEPS + len(VALUES)
HUD_ACTIVE = 3


def get_step(now_s: float) -> tuple[int, bool]:
  """Number of the value, 0 for none, and if cruise is shown as active. The screen uses the same clock, so it shows the same"""
  steps = int(now_s / STEP_S) % (2 * PASS_STEPS)
  return max(steps % PASS_STEPS - PAUSE_STEPS + 1, 0), steps >= PASS_STEPS


def is_parked(CS) -> bool:
  return CS.standstill and CS.gearShifter == car.CarState.GearShifter.park


class LeadDisplayTest:
  def __init__(self, CP_SP):
    self.CP_SP = CP_SP

  def update(self, CS, CC, now_s: float, lead_distance: int, set_speed: float, hud_status: int) -> tuple[int, float, int]:
    if not self.CP_SP.flags & VolkswagenFlagsSP.LEAD_DISPLAY_TEST or not is_parked(CS.out) or CC.enabled:
      return lead_distance, set_speed, hud_status
    number, active = get_step(now_s)
    return VALUES[number - 1] if number else 0, 100. + number, HUD_ACTIVE if active else hud_status

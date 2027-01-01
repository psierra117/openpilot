"""
Finds out how the instrument cluster shows the distance to the car ahead (ACC_Abstandsindex in ACC_02), for MQB cars

While the car is parked it goes through the values 1 to 15, always from 1 on, with cruise shown as active. It starts after START_S,
so that there is time to get the camera ready. In the first test the cluster reported the ACC messages as inconsistent, followed
by a cruise fault, right after the value 16 and after 12 s with cruise shown as active. So no higher values, and the real cruise
status in between.
Only the display message changes, nothing that accelerates or brakes. The set speed in the cluster is 100 + the value.
"""
from opendbc.car.structs import car
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP

START_S = 30.
STEP_S = 2.
MAX_VALUE = 15
GROUP = 4  # values, then a step with the real status and without a car
HUD_ACTIVE = 3
STEPS = (0, 0, *(v for first in range(1, MAX_VALUE + 1, GROUP) for v in (*range(first, min(first + GROUP, MAX_VALUE + 1)), 0)))


def get_value(elapsed_s: float) -> int:
  """After START_S, 0 for the real status without a car"""
  return STEPS[int((elapsed_s - START_S) / STEP_S) % len(STEPS)]


def is_parked(CS) -> bool:
  return CS.standstill and CS.gearShifter == car.CarState.GearShifter.park


class LeadDisplayTest:
  def __init__(self, CP_SP):
    self.CP_SP = CP_SP
    self._start_s: float | None = None

  def update(self, CS, CC, now_s: float, lead_distance: int, set_speed: float, hud_status: int) -> tuple[int, float, int]:
    if not self.CP_SP.flags & VolkswagenFlagsSP.LEAD_DISPLAY_TEST or not is_parked(CS.out) or CC.enabled:
      self._start_s = None
      return lead_distance, set_speed, hud_status
    if self._start_s is None:
      self._start_s = now_s
    if now_s - self._start_s < START_S:
      return lead_distance, set_speed, hud_status
    value = get_value(now_s - self._start_s)
    return value, 100. + value, HUD_ACTIVE if value else hud_status

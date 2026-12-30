"""
Reminds the driver to press the brake shortly after openpilot stopped the car. Cars whose ACC can only follow to a stop
let go of the brakes, or fault, a few seconds after standing still. Warning only: it doesn't change gas or brake.
"""
from openpilot.common.realtime import DT_CTRL
from openpilot.sunnypilot.selfdrive.car.mqb import is_mqb, is_pq

PARAM = "StandstillBrakeAlert"
ALERT_DELAY = 1.5  # s standing still


def standstill_brake_alert_enabled(CP, params) -> bool:
  # not tested on a PQ car yet
  supported = is_mqb(CP.brand, CP.flags) or is_pq(CP.brand, CP.flags)
  return bool(supported and CP.openpilotLongitudinalControl and params.get_bool(PARAM))


class StandstillBrakeAlert:
  def __init__(self):
    self.frames = 0

  def update(self, CS, engaged: bool) -> bool:
    waiting = engaged and CS.standstill and not CS.brakePressed and not CS.gasPressed and not CS.parkingBrake
    self.frames = self.frames + 1 if waiting else 0
    return self.frames * DT_CTRL >= ALERT_DELAY

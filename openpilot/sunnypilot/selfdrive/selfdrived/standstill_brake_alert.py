"""
Reminds the driver to press the brake shortly after openpilot stopped the car. Cars whose ACC can only follow to a stop
let go of the brakes, or fault, a few seconds after standing still. Warning only: it doesn't change gas or brake.
"""
from openpilot.common.realtime import DT_CTRL

ALERT_DELAY = 1.5  # s standing still


class StandstillBrakeAlert:
  def __init__(self):
    self.frames = 0

  def update(self, CS, engaged: bool) -> bool:
    waiting = engaged and CS.standstill and not CS.brakePressed and not CS.gasPressed and not CS.parkingBrake
    self.frames = self.frames + 1 if waiting else 0
    return self.frames * DT_CTRL >= ALERT_DELAY

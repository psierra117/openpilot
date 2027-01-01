"""When the cluster asks for the brake, like the original ACC of cars that can only follow to a stop

While the car creeps up to a standing car, so earlier than the alert on the device, and until the driver presses a pedal, the car
ahead drives off or cruise is off. It's only a text, it changes neither gas nor brake.
"""
from opendbc.car import structs
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP

LongCtrlState = structs.CarControl.Actuators.LongControlState
VisualAlert = structs.CarControl.HUDControl.VisualAlert

KPH = 1 / 3.6
CREEPING = (5. * KPH, 6. * KPH)  # m/s, below the first it starts, above the second it ends
LEAD_STANDS = (0.5, 1.)  # m/s, the same for the car ahead, its measured speed is never quite 0
LEAD_NEAR = 15.  # m


class BrakePrompt:
  def __init__(self, CP_SP):
    self.CP_SP = CP_SP
    self.active = False

  def update(self, CS, CC, CC_SP) -> bool:
    self.active = bool(self.CP_SP.flags & VolkswagenFlagsSP.BRAKE_PROMPT) and self._needed(CS.out, CC, CC_SP.leadOne)
    return self.active

  def _needed(self, out, CC, lead) -> bool:
    if not CC.longActive or out.brakePressed or out.gasPressed or out.parkingBrake or out.vEgo > CREEPING[self.active]:
      return False
    if CC.hudControl.visualAlert in (VisualAlert.steerRequired, VisualAlert.ldw):  # the hands on the wheel come first
      return False
    lead_stands = lead.status and lead.dRel < LEAD_NEAR and lead.vLead < LEAD_STANDS[self.active]
    return bool(out.standstill or CC.actuators.longControlState == LongCtrlState.stopping or lead_stands)

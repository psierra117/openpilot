"""
For cars whose ACC can only follow to a stop: standing still it faults after about a second.

StandstillBrakeAlert asks the driver to press the brake as soon as openpilot is stopping the car, not only once it stands.
Warning only: it doesn't change gas or brake. resume_blocked refuses to engage while the car stands still, because the ACC would
fault, also with the brake held. With the gas pressed it's allowed, the car is about to move.
"""
from opendbc.car.structs import car
from openpilot.sunnypilot.selfdrive.car.mqb import is_mqb, is_pq
from openpilot.sunnypilot.selfdrive.selfdrived.events_base import ET, Alert, NoEntryAlert

LongCtrlState = car.CarControl.Actuators.LongControlState

PARAM = "StandstillBrakeAlert"
STOPPING_SPEED = 1.  # m/s, only the very end of stopping


def standstill_brake_alert_enabled(CP, params) -> bool:
  # not tested on a PQ car yet
  supported = is_mqb(CP.brand, CP.flags) or is_pq(CP.brand, CP.flags)
  return bool(supported and CP.openpilotLongitudinalControl and params.get_bool(PARAM))


def press_brake(CS, engaged: bool, long_control_state) -> bool:
  stopping = CS.standstill or (long_control_state == LongCtrlState.stopping and CS.vEgo < STOPPING_SPEED)
  return bool(engaged and stopping and not CS.brakePressed and not CS.gasPressed and not CS.parkingBrake)


def resume_blocked(CS) -> bool:
  return bool(CS.standstill and not CS.gasPressed)


def resume_blocked_alert() -> Alert:
  alert = NoEntryAlert("Start Rolling First")
  alert.alert_type, alert.event_type = f"standstillResumeBlocked/{ET.NO_ENTRY}", ET.NO_ENTRY
  return alert

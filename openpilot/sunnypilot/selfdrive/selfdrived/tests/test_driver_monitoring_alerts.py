"""The alerts this fork adds must never cover an orange or red driver monitoring alert, not even for a moment."""
import pytest

from openpilot.cereal import custom, log
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import ET, EVENT_NAME, EVENTS
from openpilot.sunnypilot.selfdrive.selfdrived.events import EVENT_NAME_SP, EVENTS_SP
from openpilot.sunnypilot.selfdrive.selfdrived.follow_distance_alert import distance_alert
from openpilot.sunnypilot.selfdrive.selfdrived.standstill_brake_alert import resume_blocked_alert

EventName = log.OnroadEvent.EventName
EventNameSP = custom.OnroadEventSP.EventName

DRIVER_MONITORING = ["driverDistracted2", "driverDistracted3", "driverUnresponsive2", "driverUnresponsive3"]


def from_table(table, names, event, event_type):
  alert = table[event][event_type]
  alert.alert_type, alert.event_type = f"{names[event]}/{event_type}", event_type
  return alert


OWN = {
  "speedLimitTooFast": lambda: from_table(EVENTS_SP, EVENT_NAME_SP, EventNameSP.speedLimitTooFast, ET.WARNING),
  "standstillPressBrake": lambda: from_table(EVENTS_SP, EVENT_NAME_SP, EventNameSP.standstillPressBrake, ET.WARNING),
  "followDistance": lambda: distance_alert(1),
  "resumeBlocked": resume_blocked_alert,
}


@pytest.mark.parametrize("own_first", [True, False])
@pytest.mark.parametrize("own", OWN)
@pytest.mark.parametrize("name", DRIVER_MONITORING)
def test_driver_monitoring_is_always_shown(name, own, own_first):
  monitoring = from_table(EVENTS, EVENT_NAME, getattr(EventName, name), ET.PERMANENT)
  own_alert = OWN[own]()
  manager = AlertManager()
  for frame in range(100):
    monitoring_on, own_on = frame >= 20 or not own_first, frame >= 20 or own_first
    manager.add_many(frame, [monitoring] * monitoring_on + [own_alert] * own_on)
    manager.process_alerts(frame, set())
    if monitoring_on:
      assert manager.current_alert.alert_type == monitoring.alert_type

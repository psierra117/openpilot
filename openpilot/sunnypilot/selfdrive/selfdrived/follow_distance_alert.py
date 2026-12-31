from openpilot.selfdrive.selfdrived.events import ET, Alert, NormalPermanentAlert
from openpilot.sunnypilot.selfdrive.car.gear_personality import DISTANCE_S


def distance_alert(distance: int) -> Alert:
  alert = NormalPermanentAlert(f"Following Distance: {DISTANCE_S[distance]} s", duration=1.5)
  alert.alert_type, alert.event_type = f"followDistanceChanged/{ET.WARNING}", ET.WARNING
  return alert

from types import SimpleNamespace

import pytest

from openpilot.sunnypilot.selfdrive.selfdrived import events


@pytest.mark.parametrize("set_speed,limit,metric,text", [(50, 70, True, "Confirm with"), (100, 50, True, "Confirm with"), (50, 50, True, ""),
                                                         (48.3, 45, False, "Confirm with"), (72.4, 45, False, "")])
def test_asks_unless_the_set_speed_is_the_limit(mocker, set_speed, limit, metric, text):
  mocker.patch.object(events, "IS_MICI", True)
  limit_ms = limit / (3.6 if metric else 2.23694)
  sm = {'longitudinalPlanSP': SimpleNamespace(speedLimit=SimpleNamespace(resolver=SimpleNamespace(speedLimitFinalLast=limit_ms)))}
  CP = SimpleNamespace(openpilotLongitudinalControl=True, pcmCruise=False)
  alert = events.speed_limit_pre_active_alert(CP, SimpleNamespace(vCruiseCluster=set_speed), sm, metric, 0, 1)  # ty: ignore[invalid-argument-type]
  assert alert.alert_text_1 == text

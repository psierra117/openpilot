import pytest

from openpilot.common.constants import CV
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver


@pytest.mark.parametrize("set_speed,new_limit,asks", [
  (100, 70, False), (70, 100, False), (80, 70, False),  # country roads
  (70, 50, True), (50, 70, True), (100, 60, True),
])
def test_asks_below_70(set_speed, new_limit, asks):
  assist = SpeedLimitAssist.__new__(SpeedLimitAssist)
  assist.is_metric, assist.v_cruise_cluster_conv, assist.speed_limit_final_last_conv = True, set_speed, new_limit
  assert assist.apply_confirm_speed_threshold == asks

  # predictive decides the same, and always asks when the set speed isn't the limit
  resolver = SpeedLimitResolver.__new__(SpeedLimitResolver)
  resolver.is_metric, resolver.speed_limit_last, resolver.speed_limit_final_last = True, set_speed * CV.KPH_TO_MS, set_speed * CV.KPH_TO_MS
  resolver.get_target_speed = lambda limit: limit  # ty: ignore[invalid-assignment]
  assert resolver._needs_confirmation(set_speed, new_limit * CV.KPH_TO_MS) == asks
  assert resolver._needs_confirmation(set_speed + 5, new_limit * CV.KPH_TO_MS)

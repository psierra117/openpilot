import pytest

from opendbc.car import structs
from opendbc.car.structs import car
from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP

KPH = CV.KPH_TO_MS


class Drive:
  """Resolver, Speed Limit Assist and the set speed together, like planner and card."""
  def __init__(self, enabled=True, max_speed=120, mode=Mode.assist, metric=True, set_speed=100):
    p = Params()
    p.put_bool("IsMetric", metric, block=True)
    p.put("SpeedLimitMode", int(mode), block=True)
    p.put("SpeedLimitOffsetType", 0, block=True)
    p.put_bool("SpeedLimitAssistMaxSpeedEnabled", enabled, block=True)
    p.put("SpeedLimitAssistMaxSpeed", max_speed, block=True)
    self.CP = car.CarParams(pcmCruise=False, openpilotLongitudinalControl=True, brand='volkswagen')
    self.CP_SP = structs.CarParamsSP(pcmCruiseSpeed=True)
    self.resolver = SpeedLimitResolver()
    self.sla = SpeedLimitAssist(self.CP, self.CP_SP)
    self.cruise = VCruiseHelper(self.CP, self.CP_SP)
    self.cruise.v_cruise_kph = self.cruise.v_cruise_cluster_kph = float(set_speed)

  def run(self, limit, seconds=3.0):
    for _ in range(int(seconds / 0.05)):
      r = self.resolver
      r.speed_limit = limit * KPH
      r.speed_limit_offset = r._get_speed_limit_offset()
      r.update_speed_limit_states()
      v = float(self.cruise.v_cruise_cluster_kph) * KPH
      self.sla.update(True, False, v, 0., v, r.speed_limit, r.speed_limit_final_last, r.speed_limit_valid, 0., EventsSP())
      self.cruise.update_speed_limit_assist(True, custom.LongitudinalPlanSP.new_message(speedLimit={
        'resolver': {'speedLimitValid': r.speed_limit_valid, 'speedLimitFinalLast': r.speed_limit_final_last},
        'assist': {'state': self.sla.state}}))
      self.cruise.update_v_cruise(car.CarState(vEgo=v, cruiseState={'available': True}), enabled=True, is_metric=True)
    return round(self.cruise.v_cruise_kph)


def test_raised_only_to_the_maximum():
  d = Drive()
  assert d.run(100) == 100
  assert d.run(145) == 120  # used to go up to 145
  assert d.run(130) == 120
  assert d.run(100) == 100  # lower limits still apply


def test_off_is_unchanged():
  d = Drive(enabled=False)
  assert d.run(100) == 100
  assert d.run(145) == 145


def test_a_higher_speed_set_by_hand_stays():
  d = Drive()
  d.run(100)
  d.run(145)
  d.cruise.v_cruise_kph = d.cruise.v_cruise_cluster_kph = 140.
  assert d.run(145, 10) == 140
  assert d.run(130, 10) == 140


@pytest.mark.parametrize("kwargs,expected", [
  ({'max_speed': 110}, 110 * KPH), ({'max_speed': 75, 'metric': False}, 75 * CV.MPH_TO_MS),
  ({'mode': Mode.warning}, float('inf')), ({'enabled': False}, float('inf')),
])
def test_maximum(kwargs, expected):
  assert Drive(**kwargs).resolver.assist_max_speed == pytest.approx(expected)

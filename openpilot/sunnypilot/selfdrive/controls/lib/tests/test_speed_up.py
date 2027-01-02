from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.cereal import log
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longitudinal_planner import get_cruise_accel
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.selfdrive.controls.lib.hypermiling import pulse_accel
from openpilot.sunnypilot.selfdrive.controls.lib.speed_up import PARAM, LongitudinalPlanSource, SpeedUp
from openpilot.sunnypilot.selfdrive.controls.lib.worth_it import HOLD_S, Slow, limit_ahead, worth_accel, worth_speed

Personality = log.LongitudinalPersonality
T = np.array(ModelConstants.T_IDXS)


class Drive:
  """The model would rather keep its speed (a_model), the car does what the lowest wish says"""
  def __init__(self, kph=70., personality=Personality.standard, a_model=0.05):
    self.speed_up, self.v, self.set, self.personality, self.a_model = SpeedUp(), kph / 3.6, kph / 3.6, personality, a_model
    self.a = self.a_cruise = 0.
    self.lead = self.left = self.right = self.stop = False
    self.brake, self.curvature = False, 0.
    self.enabled, self.gas, self.curve, self.source, self.plan = True, False, 0., LongitudinalPlanSource.cruise, None
    self.hardest = self.step = 0.
    self.slow: Slow | None = None
    self.eco = False  # "Hypermiling in E"
    self.limit = 0.
    self.jitter = self.plan_jitter = 0.
    self.drops = 0
    self.rng = np.random.default_rng(1)
    self.run(1.)

  def run(self, seconds):
    for _ in range(round(seconds / DT_MDL)):
      a_model = self.a_model + self.rng.uniform(-self.jitter, self.jitter)
      jump = self.rng.uniform(-self.plan_jitter, self.plan_jitter) * (T > 3.)
      plan = np.maximum(self.v + jump + (self.a_model * T if self.plan is None else self.plan * np.minimum(T / 6., 1.)), 0.)
      sm = {"radarState": NS(leadOne=NS(present=self.lead), leadTwo=NS(present=False)),
            "carState": NS(vEgo=self.v, leftBlinker=self.left, rightBlinker=self.right, gasPressed=self.gas),
            "controlsState": NS(curvature=self.curvature),
            "selfdriveState": log.SelfdriveState.new_message(personality=self.personality).as_reader(),
            "modelV2": NS(velocity=NS(x=list(plan)), action=NS(shouldStop=self.stop))}
      self.speed_up.update(sm, self.enabled, self.gas, self.brake, self.v, self.set, self.eco, self.limit / 3.6)
      prev = self.a
      self.a_cruise = get_cruise_accel(self.set, self.v, self.a_cruise, prev, DT_MDL)
      self.a = min(self.a_cruise, self.speed_up.lift(sm, a_model, self.a_cruise, prev, self.curve, self.source,
                                                      slows_ahead=[self.slow] if self.slow else [],
                                                      raise_accel=pulse_accel(self.v) if self.eco else None))
      self.drops += self.a < prev - 0.1
      if self.a > a_model:
        self.step = max(self.step, self.a - prev)
      self.v += self.a * DT_MDL
      if self.slow:
        self.slow = self.slow._replace(distance=self.slow.distance - self.v * DT_MDL)
      self.hardest = max(self.hardest, self.a)

  def raise_to(self, kph):
    self.set = kph / 3.6
    return self

  @property
  def kph(self):
    return self.v * 3.6


@pytest.mark.parametrize("personality,accel,seconds", [(Personality.relaxed, 0.5, 19.), (Personality.standard, 1.0, 11.5), (Personality.aggressive, 1.6, 8.5)])
def test_reaches_the_higher_speed(personality, accel, seconds):
  d = Drive(personality=personality).raise_to(100)
  d.run(seconds)
  assert 98 < d.kph <= 100.5 and d.hardest == pytest.approx(accel, abs=0.01)
  d.run(5.)
  assert not d.speed_up.active and d.kph <= 100.5


def test_comes_gradually():
  d = Drive(kph=50).raise_to(70)
  d.run(12.)
  d.raise_to(100).run(12.)  # also the second time
  d.a_model, d.jitter = -0.2, 0.1  # around the point where the model counts as holding back for a reason
  d.raise_to(130).run(5.)
  assert d.hardest > 0.7 and 0. < d.step <= 0.6 * DT_MDL + 1e-6


def test_nothing_at_the_set_speed():
  d = Drive()
  d.run(10.)
  assert not d.speed_up.active and d.hardest <= 0.06
  d.v = d.set - 1.  # a little slower is up to the model
  d.run(3.)
  assert not d.speed_up.active and d.hardest <= 0.06


def test_falling_behind_starts_it_and_it_holds():
  d = Drive(kph=100, personality=Personality.relaxed, a_model=-0.12)  # drifts down on a clear road, as on a real drive
  d.run(1.)
  slowest, d.drops = 100., 0
  for _ in range(60):
    d.run(1.)
    slowest = min(slowest, d.kph)
  assert slowest > 93 and 99 < d.kph <= 100.5 and d.speed_up.active and d.drops == 0 and d.hardest <= 0.51
  d.a_model = -0.6  # a reason
  d.run(DT_MDL)
  assert d.a <= -0.5


@pytest.mark.parametrize("reason", [{"lead": True}, {"right": True}, {"stop": True}, {"curve": -0.2}, {"source": LongitudinalPlanSource.sccVision},
                                    {"a_model": -0.36}, {"gas": True}, {"brake": True}, {"enabled": False}])
def test_falling_behind_for_a_reason(reason):
  d = Drive()
  for key, value in reason.items():
    setattr(d, key, value)
  d.run(0.5)
  for _ in range(60):
    d.v = 60 / 3.6
    d.run(DT_MDL)
  assert not d.speed_up.active


@pytest.mark.parametrize("reason", [{"lead": True}, {"right": True}, {"stop": True}, {"curve": -0.2}, {"source": LongitudinalPlanSource.sccVision},
                                    {"a_model": -0.4}, {"plan": -2.}, {"plan": -30.}])
def test_the_models_reasons_count(reason):
  d = Drive()
  for key, value in reason.items():
    setattr(d, key, value)
  d.run(2.)
  d.hardest = 0.
  d.raise_to(100).run(4.)
  assert d.speed_up.active and d.hardest <= 0.06
  d.run(20.)
  # not after a stop or a turn, nor when the model slowed the car down a lot: it would be a surprise
  goes_on = not {"right", "stop", "a_model"} & set(reason) and reason.get("plan") != -30.  # -30: a planned stop
  assert d.speed_up.active == goes_on and d.hardest <= 0.06
  for key in reason:
    setattr(d, key, {"a_model": 0.05, "plan": None, "curve": 0., "source": LongitudinalPlanSource.cruise}.get(key, False))
  d.run(0.9 if {"lead", "source"} & set(reason) else 0.)
  assert d.hardest <= 0.06
  d.run(5.)
  assert (d.hardest > 0.7) == goes_on


def test_goes_on_only_when_the_car_ahead_is_really_gone():
  d = Drive().raise_to(100)
  d.lead, d.a_model = True, -0.5  # the model slows down for it
  d.run(20.)
  for _ in range(3):  # the radar loses it for a moment
    d.lead, d.a_model = False, 0.05
    d.run(2.8)
    d.lead = True
    d.run(0.5)
  assert d.speed_up.active and d.hardest <= 0.06
  d.lead = False
  d.run(6.)
  assert d.hardest > 0.7


def test_a_car_appears_while_speeding_up():
  d = Drive().raise_to(100)
  d.run(3.)
  assert d.a > 0.7
  d.lead = True
  d.run(DT_MDL)
  assert d.a <= 0.06


def test_left_blinker_only_blocks_at_low_speeds():
  fast, slow = Drive(kph=80), Drive(kph=40)
  for d, kph in ((fast, 120), (slow, 50)):
    d.left = True
    d.raise_to(kph).run(3.)
  assert fast.hardest > 0.7 and slow.hardest <= 0.06


def test_the_driver_ends_it():
  d = Drive().raise_to(100)
  d.run(2.)
  d.enabled = False
  d.run(0.2)
  assert not d.speed_up.active
  d = Drive().raise_to(100)
  d.run(2.)
  d.raise_to(70).run(0.2)
  assert not d.speed_up.active


def test_a_lower_set_speed_that_is_still_far_away():
  d = Drive(kph=25, personality=Personality.aggressive).raise_to(101)
  d.run(1.)
  d.raise_to(100)
  d.hardest = 0.
  d.run(5.)
  assert d.speed_up.active and d.hardest > 1.5


def test_goes_on_after_mild_slowing_but_not_after_a_lot():
  for seconds, goes_on in ((6., True), (14., False)):  # 2.4 and 5.6 m/s slower
    d = Drive(kph=80).raise_to(100)
    d.a_model = -0.4
    d.run(seconds)
    d.a_model, d.hardest = 0.05, 0.
    d.run(8.)
    assert (d.hardest > 0.7) == goes_on, seconds
  d.raise_to(110).run(3.)  # the driver asks for more
  assert d.hardest > 0.7


@pytest.mark.parametrize("reason", [{"lead": True}, {"source": LongitudinalPlanSource.sccVision}])
@pytest.mark.parametrize("holds", [False, True])
def test_into_a_village_behind_a_car_or_in_a_curve(reason, holds):
  d = Drive(kph=100, a_model=-0.12 if holds else 0.05)
  d.run(20.)
  assert d.speed_up.active == holds
  for key, value in reason.items():
    setattr(d, key, value)
  d.a_model = -1.
  d.run(13.)
  d.lead, d.source, d.a_model = False, LongitudinalPlanSource.cruise, 0.
  before = d.kph
  d.run(30.)
  assert before < 65 and not d.speed_up.active and d.kph < before + 1


@pytest.mark.parametrize("reason", [{"lead": True}, {"source": LongitudinalPlanSource.sccVision}])
@pytest.mark.parametrize("set_kph,slow_kph", [(70, 50), (50, 30), (100, 80), (70, 58)])
@pytest.mark.parametrize("holds", [False, True])
def test_into_a_slower_road_behind_a_car_or_in_a_curve(reason, set_kph, slow_kph, holds):
  d = Drive(kph=set_kph, a_model=-0.12 if holds else 0.05)
  d.run(40.)
  assert d.speed_up.active == holds
  for key, value in reason.items():
    setattr(d, key, value)
  d.a_model = -0.6
  while d.kph > slow_kph:
    d.run(DT_MDL)
  d.a_model = 0.
  d.run(5.)
  d.lead, d.source = False, LongitudinalPlanSource.cruise
  d.run(40.)
  assert not d.speed_up.active and d.kph < slow_kph + 1
  d.gas = True  # the driver asks
  d.run(0.3)
  d.gas = False
  d.run(15.)
  assert d.kph > set_kph - 2


def test_a_little_slower_behind_a_car():
  d = Drive(kph=100)
  d.lead, d.a_model = True, -0.5
  d.run(4.)
  d.lead, d.a_model = False, -0.1
  d.run(20.)
  assert d.speed_up.active and d.kph > 97


@pytest.mark.parametrize("a_model", [-0.8, 0.])  # the model slows down as well, or only cruise does
def test_after_a_lower_set_speed(a_model):
  d = Drive(kph=100)
  d.a_model = a_model
  d.raise_to(70)
  while d.kph > 70.5:
    d.run(DT_MDL)
  d.a_model = -0.12
  slowest = 100.
  for _ in range(60):
    d.run(1.)
    slowest = min(slowest, d.kph)
  assert slowest > 62 and d.kph > 68 and d.speed_up.active


def test_rolling_is_not_blocked_by_a_long_turn_signal():
  d = Drive(kph=100)
  d.right = True
  d.run(7.)
  d.right = False
  d.run(1.5)
  assert d.speed_up._over
  sm = {"radarState": NS(leadOne=NS(present=False), leadTwo=NS(present=False)), "controlsState": NS(curvature=0.),
        "carState": NS(vEgo=d.v, leftBlinker=False, rightBlinker=False, gasPressed=False),
        "selfdriveState": NS(personality=Personality.relaxed), "modelV2": NS(velocity=NS(x=[d.v] * len(T)), action=NS(shouldStop=False))}
  assert d.speed_up.lift(sm, 0., 0.2, 0.19, 0., LongitudinalPlanSource.cruise, 0.2) == pytest.approx(0.2)
  assert d.speed_up.lift(sm, 0., 0.2, 0.19, 0., LongitudinalPlanSource.cruise) == 0.


def test_a_higher_set_speed_while_it_holds():
  d = Drive(kph=70, a_model=-0.12)
  d.run(30.)
  assert d.speed_up.active
  d.raise_to(110).run(20.)
  assert d.kph > 105


def test_a_village_after_the_set_speed_was_reached():
  d = Drive(kph=100, a_model=-0.8)
  d.run(15.)
  d.a_model = 0.
  before = d.kph
  d.run(30.)
  assert before < 60 and not d.speed_up.active and d.kph < before + 1
  d.gas = True
  d.run(0.3)
  d.gas = False
  d.run(3.)
  assert d.speed_up.active


def test_the_gas_pedal():
  d = Drive().raise_to(100)
  d.run(1.)
  d.gas = True
  d.run(0.5)
  d.gas, d.hardest = False, 0.
  d.run(3.)
  assert d.speed_up.active and d.hardest > 0.7  # goes on
  d = Drive()
  d.gas = True
  d.raise_to(100).run(1.)  # raised while on the pedal: from when it's let go
  assert not d.speed_up.active
  d.gas = False
  d.run(0.2)
  assert d.speed_up.active


def test_not_after_the_gas_pedal_at_the_set_speed():
  d = Drive()
  d.v = 80 / 3.6
  d.gas = True
  d.run(0.3)
  d.gas = False
  d.run(1.)
  assert not d.speed_up.active


def test_nothing_while_braking():
  d = Drive().raise_to(100)
  d.run(2.)
  d.brake = True
  d.run(2.)
  assert not d.speed_up.active and d.a <= 0.06


@pytest.mark.parametrize("personality", [Personality.relaxed, Personality.standard, Personality.aggressive])
def test_steady_with_a_jumping_plan(personality):
  d = Drive(personality=personality, a_model=-0.1)
  d.plan_jitter = 2.  # as on the road: one frame 2 m/s slower, the next one faster
  d.raise_to(110).run(5.)
  assert d.drops == 0 and d.speed_up.active


def test_steady_when_smart_cruise_control_flickers():
  d = Drive(personality=Personality.aggressive).raise_to(130)
  d.run(3.)
  for _ in range(5):
    d.source = LongitudinalPlanSource.sccMap
    d.run(0.1)
    d.source = LongitudinalPlanSource.cruise
    d.run(0.15)
  assert d.drops == 0 and d.a > 1.5
  d.source = LongitudinalPlanSource.sccMap  # a real curve
  d.run(0.4)
  d.source = LongitudinalPlanSource.cruise
  d.run(0.5)
  assert d.a <= 0.06 and d.drops == 1


def test_letting_go_of_the_gas_pedal_in_a_roundabout():
  d = Drive(kph=28, personality=Personality.aggressive)
  d.gas, d.curvature = True, 0.05
  d.raise_to(100).run(1.)
  d.gas, d.hardest = False, 0.
  d.run(2.)
  d.curvature = 0.  # from one side to the other
  d.run(0.5)
  d.curvature = -0.05
  d.run(0.5)
  assert d.speed_up.active and d.hardest <= 0.06
  d.curvature = 0.
  d.run(4.)
  assert d.hardest > 1.5


def test_real_slowing_down_counts_soon():
  for plan, seconds in ((-2.5, 0.6), (-4., DT_MDL)):
    d = Drive(personality=Personality.aggressive).raise_to(120)
    d.run(3.)
    assert d.a > 1.5
    d.plan = plan
    d.run(seconds)
    assert d.a <= 0.06


def test_turning_cruise_on_with_a_preselected_speed():
  d = Drive()
  d.enabled = False
  d.raise_to(100).run(0.5)
  assert not d.speed_up.active
  d.enabled = True
  d.run(0.2)
  assert d.speed_up.active


def test_a_broken_plan_lifts_nothing():
  d = Drive().raise_to(100)
  sm = {"radarState": NS(leadOne=NS(present=False), leadTwo=NS(present=False)),
        "carState": NS(vEgo=20., leftBlinker=False, rightBlinker=False, gasPressed=False),
        "controlsState": NS(curvature=0.), "selfdriveState": NS(personality=Personality.standard),
        "modelV2": NS(velocity=NS(x=[]), action=NS(shouldStop=False))}
  d.speed_up.active = True
  for plan in ([], [float('nan')] * len(T)):
    sm["modelV2"].velocity.x = plan
    assert d.speed_up.lift(sm, 0.05, 1., 0., 0., LongitudinalPlanSource.cruise) == 0.05
  d.run(1.)
  assert d.speed_up._slowing == d.speed_up._slowing  # nothing stays behind


class TestToggle:
  def drive(self, on: bool | None) -> Drive:
    params = Params()
    params.remove(PARAM)
    if on is not None:
      params.put_bool(PARAM, on, block=True)
    d = Drive()
    d.speed_up = SpeedUp(params=params)
    d.run(1.)
    return d

  def test_on_by_default(self):
    for on in (None, True):
      d = self.drive(on).raise_to(100)
      d.run(11.5)
      assert d.kph > 98

  def test_off_leaves_it_to_the_model(self):
    d = self.drive(False).raise_to(100)
    d.run(10.)
    assert not d.speed_up.active and d.hardest == pytest.approx(d.a_model)
    d = self.drive(False)
    d.v -= 10 / 3.6  # fell behind
    d.run(5.)
    assert not d.speed_up.active and d.hardest == pytest.approx(d.a_model)

  def test_off_still_lets_the_car_roll(self):
    d = self.drive(False).raise_to(100)
    d.a_model = 0.
    d.run(2.)
    sm = {"radarState": NS(leadOne=NS(present=False), leadTwo=NS(present=False)),
          "carState": NS(vEgo=d.v, leftBlinker=False, rightBlinker=False, gasPressed=False),
          "controlsState": NS(curvature=0.), "selfdriveState": NS(personality=Personality.relaxed),
          "modelV2": NS(velocity=NS(x=list(d.v + 0. * T)), action=NS(shouldStop=False))}
    assert d.speed_up.lift(sm, 0., 1., 0.3, 0., LongitudinalPlanSource.cruise, a_roll=0.3) == pytest.approx(0.3)

  def test_switched_while_driving(self):
    d = self.drive(True).raise_to(100)
    d.run(3.5)
    assert d.speed_up.active
    Params().put_bool(PARAM, False, block=True)
    d.run(3.5)
    assert not d.speed_up.active and d.a <= d.a_model + 0.01
    Params().put_bool(PARAM, True, block=True)
    d.run(3.5)
    d.raise_to(110).run(1.)
    assert d.speed_up.active

  def test_hypermiling_helps_also_when_off(self):
    d = self.drive(False)
    d.eco, d.personality = True, Personality.relaxed
    d.v = 40 / 3.6
    d.set = d.v
    d.run(1.)
    d.raise_to(100).run(3.)
    assert d.speed_up.active and 0.95 < d.hardest < 1.01
    d.run(12.)
    assert d.kph > 80. and 0.78 < d.a < 0.82
    d.eco = False  # another gear
    d.run(1.)
    assert not d.speed_up.active and d.a <= d.a_model + 0.01

  def test_hypermiling_gives_way_as_well(self):
    d = self.drive(False)
    d.eco = True
    d.raise_to(100).run(3.)
    d.lead = True
    d.run(1.)
    assert d.a <= d.a_model + 0.01


PERSONALITIES = (Personality.relaxed, Personality.standard, Personality.aggressive)


def until_it_brakes(d):
  """Returns the highest speed in km/h and how long it stayed within 2 km/h of it"""
  top, speeds = 0., []
  while d.slow.distance > max(0., d.v ** 2 - d.slow.speed ** 2) / 2 / d.slow.decel:
    d.run(DT_MDL)
    speeds.append(d.kph)
  top = max(speeds)
  return top, sum(v > top - 2. for v in speeds) * DT_MDL


@pytest.mark.parametrize("personality", PERSONALITIES)
@pytest.mark.parametrize("distance", [200, 400, 700, 1000])
def test_not_for_nothing(personality, distance):
  d = Drive(50, personality, a_model=-0.05).raise_to(150)  # the model itself doesn't speed up
  d.slow = limit_ahead(50 / 3.6, distance, personality)
  top, held = until_it_brakes(d)
  assert top < 145.
  if top > 55.:
    assert held > HOLD_S[personality] * 0.8


def test_more_in_sport_than_in_eco():
  tops = []
  for personality in PERSONALITIES:
    d = Drive(50, personality).raise_to(100)
    d.slow = limit_ahead(50 / 3.6, 500, personality)
    tops.append(until_it_brakes(d)[0])
  assert tops[0] + 5 < tops[1] < tops[2] - 5


def test_it_only_holds_when_its_close_and_goes_on_afterwards():
  d = Drive(60).raise_to(100)
  d.slow = Slow(50 / 3.6, 150, 1.)
  d.run(4.)
  assert d.kph == pytest.approx(60, abs=1)
  d.slow = None
  d.run(15.)
  assert d.kph > 90


def test_a_limit_far_away_or_not_lower_changes_nothing():
  for slow in (Slow(50 / 3.6, 3000, 1.), Slow(100 / 3.6, 100, 1.), Slow(50 / 3.6, 0., 1.)):
    assert worth_accel(70 / 3.6, 100 / 3.6, [slow], Personality.standard) is None
  assert worth_accel(70 / 3.6, 100 / 3.6, [], Personality.standard) is None


def test_up_to_a_limit_that_is_higher_than_the_speed():
  assert worth_speed(50 / 3.6, Slow(80 / 3.6, 50, 1.), 1., 15.) == pytest.approx(80 / 3.6)


def test_the_closest_one_counts():
  slows = [Slow(50 / 3.6, 2000, 1.), Slow(50 / 3.6, 100, 1.)]
  assert worth_accel(70 / 3.6, 100 / 3.6, slows, Personality.standard) == 0.


def test_it_never_brakes():
  d = Drive(80, a_model=0.05).raise_to(100)
  d.slow = Slow(30 / 3.6, 60, 1.)
  before = d.v
  d.run(1.5)
  assert d.v >= before - 0.01


@pytest.mark.parametrize("limit,goes", [(100., True), (130., True), (0., False), (70., False)])
def test_goes_on_after_a_slow_car_if_the_limit_is_known(limit, goes):
  d = Drive(kph=100.)
  d.limit, d.lead, d.a_model = limit, True, -0.5
  d.run(18.)
  assert d.kph < 70.
  d.lead, d.a_model = False, 0.05
  d.run(3.)
  assert not d.speed_up.active
  d.run(17.)
  assert (d.kph > 80.) == goes


@pytest.mark.parametrize("other", [{"a_model": -0.5}, {"stop": True}, {"right": True}, {"source": LongitudinalPlanSource.sccVision}])
def test_doesnt_go_on_if_it_wasnt_only_the_car(other):
  d = Drive(kph=100.)
  d.limit, d.lead, d.a_model = 100., True, -0.5
  d.run(10.)
  d.lead = "source" in other and False
  for key, value in other.items():
    setattr(d, key, value)
  d.a_model = -0.5
  d.run(8.)
  d.stop = d.right = False
  d.source, d.a_model = LongitudinalPlanSource.cruise, 0.05
  v = d.kph
  d.run(15.)
  assert d.kph < v + 5.


class Behind(Drive):
  """Another car ahead. In place of the MPC a simple law for keeping the distance, which shouldn't have to do much"""
  def __init__(self, gap, lead_kph, kph=70., **kwargs):
    self.lead_v, self.hidden = lead_kph / 3.6, False
    self.gap: float | None = None
    self.log: list[tuple[float, float, float | None]] = []
    super().__init__(kph, **kwargs)
    self.gap = gap
    self.log.clear()

  def run(self, seconds):
    for _ in range(round(seconds / DT_MDL)):
      plan = self.v + self.a_model * T
      gap = None if self.hidden else self.gap
      lead = NS(present=gap is not None, dRel=gap, vLead=self.lead_v)
      sm = {"radarState": NS(leadOne=lead, leadTwo=NS(present=False)), "controlsState": NS(curvature=self.curvature),
            "carState": NS(vEgo=self.v, leftBlinker=False, rightBlinker=False, gasPressed=False),
            "selfdriveState": log.SelfdriveState.new_message(personality=self.personality).as_reader(),
            "modelV2": NS(velocity=NS(x=list(plan)), action=NS(shouldStop=False))}
      self.speed_up.update(sm, True, False, False, self.v, self.set, False, self.limit / 3.6)
      prev, self.a_cruise = self.a, get_cruise_accel(self.set, self.v, self.a_cruise, self.a, DT_MDL)
      self.a = min(self.a_cruise, self.speed_up.lift(sm, self.a_model, self.a_cruise, prev, 0., self.source, follow_distance=1.75 * self.v + 6.))
      if gap is not None:
        wanted = 1.75 * self.v + 6. + self.v * (self.v - self.lead_v) / (2. * 1.2)
        self.follow = 1. - (max(wanted, 1.) / max(gap, 1.)) ** 2
        self.a = min(self.a, self.follow)
      self.v += self.a * DT_MDL
      if self.gap is not None:
        self.gap += (self.lead_v - self.v) * DT_MDL
      self.log.append((self.a, self.v, self.gap))


def test_a_car_far_ahead_doesnt_end_it_at_once():
  """As on a real drive: 96 km/h, 120 m. It went from 0.8 to 0.04 m/s^2 in 0.4 s"""
  d = Behind(None, 95., kph=80.)
  d.raise_to(110).run(4.)
  before, d.gap = d.a, 120.
  d.log.clear()
  d.run(30.)
  a = [x for x, _, _ in d.log]
  assert before > 0.7 and a[8] > 0.5 and float(np.diff(a).min()) > -0.05
  assert max(v for _, v, _ in d.log) < d.lead_v + 2.5  # a bit over CLOSING


@pytest.mark.parametrize("gap,lead_kph", [(80., 70.), (150., 80.), (60., 72.)])
def test_closes_the_gap_gently(gap, lead_kph):
  d = Behind(gap, lead_kph, a_model=0.)
  d.raise_to(100).run(90.)
  accels = [a for a, _, _ in d.log]
  assert min(g / v for _, v, g in d.log if g is not None) > 1.75 and min(accels) > -0.4 and max(accels) <= 1.
  assert d.gap is not None and d.gap < min(gap, 62.) and abs(d.v - d.lead_v) < 0.5 and max(v for _, v, _ in d.log) < d.lead_v + 2.1


@pytest.mark.parametrize("gap,lead_kph", [(40., 70.), (80., 55.)])
def test_near_or_slower_is_up_to_the_model(gap, lead_kph):
  d = Behind(gap, lead_kph)
  d.raise_to(100).run(2.)
  assert d.hardest <= 0.06 and max(a for a, _, _ in d.log[20:]) <= 0.06


def test_a_car_that_is_lost_for_a_moment_doesnt_change_much():
  d = Behind(90., 75.)
  d.raise_to(100).run(5.)
  for _ in range(5):
    d.hidden = not d.hidden
    before = d.a
    d.run(0.5)
    assert abs(d.a - before) < 0.3


def test_goes_on_when_the_car_ahead_gets_away():
  d = Behind(40., 70., kph=90.)
  d.limit, d.a_model = 100., -0.5
  d.raise_to(100).run(12.)
  assert d.v < 75 / 3.6
  d.a_model, d.lead_v, d.gap = 0.05, 90 / 3.6, 60.
  d.run(25.)
  assert d.v > 82 / 3.6


@pytest.mark.parametrize("eases,lead_kph", [(True, 50.), (False, 40.)])
def test_eases_off_behind_a_slower_car(eases, lead_kph):
  """Already more than 7 km/h faster when it shows up. Much slower ones are up to the model at once"""
  d = Behind(None, lead_kph, kph=50.)
  d.raise_to(80).run(4.)
  assert d.a > 0.7 and d.v > d.lead_v + 2.2
  d.gap = 120.
  d.log.clear()
  d.run(4.)
  a = [x for x, _, _ in d.log]
  assert (a[10] > 0.3) == eases and a[-1] <= 0.06
  if eases:
    assert min(np.diff(a)) > -0.05

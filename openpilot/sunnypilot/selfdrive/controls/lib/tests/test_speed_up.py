from types import SimpleNamespace as NS

import numpy as np
import pytest

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longitudinal_planner import get_cruise_accel
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.selfdrive.controls.lib.speed_up import LongitudinalPlanSource, SpeedUp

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
      self.speed_up.update(sm, self.enabled, self.gas, self.brake, self.v, self.set)
      prev = self.a
      self.a_cruise = get_cruise_accel(self.set, self.v, self.a_cruise, prev, DT_MDL)
      self.a = min(self.a_cruise, self.speed_up.lift(sm, a_model, self.a_cruise, prev, self.curve, self.source))
      self.drops += self.a < prev - 0.1
      if self.a > a_model:
        self.step = max(self.step, self.a - prev)
      self.v += self.a * DT_MDL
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


def test_nothing_without_a_higher_set_speed():
  d = Drive()
  d.run(10.)
  assert not d.speed_up.active and d.hardest <= 0.06
  d.v = 60 / 3.6  # slowed down for something: that's not a higher set speed
  d.run(1.)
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
  goes_on = bool({"lead", "curve", "source"} & set(reason))  # the others: doesn't start much later, when it's a surprise
  assert d.speed_up.active == goes_on and d.hardest <= 0.06
  for key in reason:
    setattr(d, key, {"a_model": 0.05, "plan": None, "curve": 0., "source": LongitudinalPlanSource.cruise}.get(key, False))
  d.run(0.9 if "curve" not in reason else 0.)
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
  d.raise_to(90).run(0.2)
  assert not d.speed_up.active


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


def test_the_gas_pedal_starts_it():
  d = Drive()
  d.set, d.v = 100 / 3.6, 85 / 3.6
  d.run(6.)
  d.speed_up.active = False  # was over, the car stays below the set speed
  d.run(3.)
  assert not d.speed_up.active
  d.gas = True
  d.run(0.3)
  d.gas = False
  d.run(15.)
  assert 98 < d.kph <= 100.5


def test_not_after_the_gas_pedal_at_the_set_speed_or_with_the_brake():
  d = Drive()
  d.v = 80 / 3.6
  d.gas = True
  d.run(0.3)
  d.gas = False
  d.run(1.)
  assert not d.speed_up.active
  d = Drive().raise_to(100)
  d.run(2.)
  d.brake = True
  d.run(0.2)
  d.brake = False
  d.run(2.)
  assert not d.speed_up.active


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

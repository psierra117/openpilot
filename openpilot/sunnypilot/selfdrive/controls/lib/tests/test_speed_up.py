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
    self.enabled, self.gas, self.curve, self.source, self.plan = True, False, 0., LongitudinalPlanSource.cruise, None
    self.hardest = self.step = 0.
    self.jitter = 0.
    self.rng = np.random.default_rng(1)
    self.run(1.)

  def run(self, seconds):
    for _ in range(round(seconds / DT_MDL)):
      a_model = self.a_model + self.rng.uniform(-self.jitter, self.jitter)
      plan = np.maximum(self.v + (self.a_model * T if self.plan is None else self.plan * np.minimum(T / 6., 1.)), 0.)
      sm = {"radarState": NS(leadOne=NS(present=self.lead), leadTwo=NS(present=False)),
            "carState": NS(vEgo=self.v, leftBlinker=self.left, rightBlinker=self.right),
            "selfdriveState": log.SelfdriveState.new_message(personality=self.personality).as_reader(),
            "modelV2": NS(velocity=NS(x=list(plan)), action=NS(shouldStop=self.stop))}
      self.speed_up.update(sm, self.enabled, self.gas, self.v, self.set)
      prev = self.a
      self.a_cruise = get_cruise_accel(self.set, self.v, self.a_cruise, prev, DT_MDL)
      self.a = min(self.a_cruise, self.speed_up.lift(sm, a_model, self.a_cruise, prev, self.curve, self.source))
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


@pytest.mark.parametrize("personality,accel,seconds", [(Personality.relaxed, 0.5, 19.), (Personality.standard, 0.8, 13.), (Personality.aggressive, 1.1, 10.5)])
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
  d.raise_to(100).run(4.)
  assert d.speed_up.active and d.hardest <= 0.06
  d.run(2.)
  assert not d.speed_up.active  # doesn't start much later, when it's a surprise
  for key in reason:
    setattr(d, key, {"a_model": 0.05, "plan": None, "curve": 0., "source": LongitudinalPlanSource.cruise}.get(key, False))
  d.run(5.)
  assert d.hardest <= 0.06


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
  assert not d.speed_up.active and d.hardest < 0.5  # over, it doesn't start again
  d = Drive()
  d.gas = True
  d.raise_to(100).run(1.)  # raised while on the pedal: from when it's let go
  assert not d.speed_up.active
  d.gas = False
  d.run(0.2)
  assert d.speed_up.active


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
  sm = {"radarState": NS(leadOne=NS(present=False), leadTwo=NS(present=False)), "carState": NS(vEgo=20., leftBlinker=False, rightBlinker=False),
        "selfdriveState": NS(personality=Personality.standard), "modelV2": NS(velocity=NS(x=[]), action=NS(shouldStop=False))}
  d.speed_up.active = True
  assert d.speed_up.lift(sm, 0.05, 1., 0., 0., LongitudinalPlanSource.cruise) == 0.05

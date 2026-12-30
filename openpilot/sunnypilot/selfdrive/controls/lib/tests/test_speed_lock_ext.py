from types import SimpleNamespace as NS

import numpy as np
import pytest

from opendbc.car import structs
from opendbc.car.structs import car
from openpilot.cereal import custom
from openpilot.common.params import Params
from openpilot.selfdrive.car import speed_lock
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.selfdrive.controls.lib.speed_lock_ext import PlannerHoldSP

KPH = 1 / 3.6
Source = custom.LongitudinalPlanSP.LongitudinalPlanSource
SlaState = custom.LongitudinalPlanSP.SpeedLimit.AssistState
ButtonType = car.CarState.ButtonEvent.Type


class Reader:
  why = ''

  def __init__(self, kph):
    self.kph = kph

  def hold(self):
    return self.kph * KPH, 1.0


def resolver(limit_kph=0):
  return NS(speed_limit_last=limit_kph * KPH, speed_limit_last_valid=limit_kph > 0)


def run(a_model=-0.3, v_kph=90, hold_kph=100, lead=None, limit=0, source=Source.cruise, curve=0.0, plan_kph=None, seconds=3.0, camera=None):
  hold = PlannerHoldSP(0.05, reader=Reader(hold_kph), ended_path=None)
  lead = NS(present=False, dRel=0.0) if lead is None else NS(present=True, dRel=lead)
  sm = {'carState': NS(gasPressed=False), 'radarState': NS(leadOne=lead)}
  plan = np.linspace(v_kph, v_kph if plan_kph is None else plan_kph, len(ModelConstants.T_IDXS)) * KPH
  model = NS(velocity=NS(x=plan))
  for _ in range(int(seconds / 0.05)):
    v_hold = hold.update_from_sm(sm, v_kph * KPH, False, resolver(limit), camera)
    out = None if v_hold is None else hold.lift_e2e(model, a_model, 0.4, v_hold, curve, source)
  return out


def test_mild_slowing_on_a_clear_road_is_lifted():
  assert run() == pytest.approx(0.4)


@pytest.mark.parametrize("kwargs", [
  {'lead': 30.0}, {'lead': 80.0}, {'lead': 150.0},
  {'source': Source.sccVision}, {'source': Source.sccMap}, {'curve': -0.2},
  {'limit': 80}, {'plan_kph': 0},
])
def test_the_model_decides(kwargs):
  assert run(**kwargs) == -0.3


@pytest.mark.parametrize("before,expected", [(None, -0.3), (0., 0.4), (100 * KPH, 0.4), (80 * KPH, -0.3)])
def test_an_offered_limit_changes_nothing(before, expected):
  assert run(limit=60, camera=NS(limit_before_offer=before)) == pytest.approx(expected)


def test_firm_and_sustained_braking_go_through():
  assert run(a_model=-1.2) == -1.2
  assert run(a_model=-0.45) == -0.45


def test_no_plan_lifts_nothing():
  hold = PlannerHoldSP(0.05, reader=Reader(100), ended_path=None)
  assert hold.lift_e2e(NS(velocity=NS(x=[])), -0.3, 0.4, 100 * KPH, 0.0, Source.cruise) == -0.3


def test_a_real_slowdown_ends_it():
  assert run(v_kph=82) is None


class Car:
  def __init__(self, tmp_path, on=True, op_long=True, v_cruise=50):
    Params().put_bool(speed_lock.PARAM, on, block=True)
    self.h = VCruiseHelper(car.CarParams(pcmCruise=False, openpilotLongitudinalControl=op_long), structs.CarParamsSP(pcmCruiseSpeed=True))
    self.t = 100.0
    self.h.speed_lock.clock = lambda: self.t
    self.h.speed_lock.path = tmp_path / 'hold.json'
    self.h.v_cruise_kph = float(v_cruise)

  def drive(self, seconds, kph, gas=False, brake=False, button=None, available=True):
    for i in range(int(seconds * 100)):
      CS = car.CarState(vEgo=kph * KPH, gasPressed=gas, brakePressed=brake, cruiseState={'available': available})
      if button is not None and i < 2:
        CS.buttonEvents = [car.CarState.ButtonEvent(type=button, pressed=i == 0)]
      self.h.update_v_cruise(CS, enabled=True, is_metric=True)
      self.t += 0.01

  def press_gas(self, kph):
    self.drive(3.2, kph, gas=True)
    self.drive(0.1, kph)

  def sla(self, limit_kph):
    self.h.update_speed_limit_assist(True, custom.LongitudinalPlanSP.new_message(speedLimit={
      'resolver': {'speedLimitValid': True, 'speedLimitFinalLast': limit_kph * KPH}, 'assist': {'state': SlaState.active}}))


def test_let_go_under_the_set_speed_keeps_it(tmp_path):
  c = Car(tmp_path)
  c.press_gas(48)
  assert c.h.speed_lock.active and c.h.v_cruise_kph == 50 == c.h.v_cruise_cluster_kph


def test_let_go_over_the_set_speed_raises_it(tmp_path):
  c = Car(tmp_path)
  c.press_gas(58)
  assert c.h.speed_lock.active and c.h.v_cruise_kph == 58 == c.h.v_cruise_cluster_kph


@pytest.mark.parametrize("kwargs", [{'on': False}, {'op_long': False}])
def test_off(tmp_path, kwargs):
  c = Car(tmp_path, **kwargs)
  c.press_gas(58)
  assert not c.h.speed_lock.active and c.h.v_cruise_kph == 50


def test_no_lock_over_112(tmp_path):
  c = Car(tmp_path, v_cruise=130)
  c.press_gas(125)
  assert not c.h.speed_lock.active and c.h.v_cruise_kph == 130


@pytest.mark.parametrize("kwargs", [{'brake': True}, {'button': ButtonType.decelCruise}, {'button': ButtonType.cancel}, {'available': False}])
def test_the_driver_ends_it(tmp_path, kwargs):
  c = Car(tmp_path)
  c.press_gas(48)
  c.drive(0.05, 48, **kwargs)
  assert not c.h.speed_lock.active


def test_a_new_speed_limit_ends_it(tmp_path):
  c = Car(tmp_path)
  c.sla(50)
  c.drive(0.1, 48)
  c.press_gas(48)
  assert c.h.speed_lock.active and c.h.v_cruise_kph == 50
  c.sla(70)
  c.drive(0.1, 48)
  assert not c.h.speed_lock.active and c.h.v_cruise_kph == 70

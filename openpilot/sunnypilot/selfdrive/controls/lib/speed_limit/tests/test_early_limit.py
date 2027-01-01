"""Whole drives: the stalk, card's set speed, the planner's side of Speed Limit Assist, and a car that does what the cruise law asks"""
import math
from types import SimpleNamespace

import pytest

from openpilot.cereal import custom, log, messaging
from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.car.cruise import VCruiseHelper
from openpilot.selfdrive.controls.lib.longitudinal_planner import A_CRUISE_MIN, get_cruise_accel
from openpilot.sunnypilot.selfdrive.controls.lib.firm_brake import FirmBrake
from openpilot.sunnypilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlannerSP
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit import speed_limit_assist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode, Policy
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.limit_pace import LimitPace
from openpilot.sunnypilot.selfdrive.controls.lib.speed_up import SpeedUp
from openpilot.selfdrive.modeld.constants import ModelConstants
from openpilot.sunnypilot.selfdrive.selfdrived.button_state_tracker import ButtonStateTracker

ButtonEvent = car.CarState.ButtonEvent
B = ButtonEvent.Type
PLUS, MINUS, RES, SET = B.accelCruise, B.decelCruise, B.resumeCruise, B.setCruise
State = custom.LongitudinalPlanSP.SpeedLimit.AssistState
Early = custom.LongitudinalPlanSP.SpeedLimit.EarlyState
Pace = custom.LongitudinalPlanSP.SpeedLimit.Pace
TOO_FAST = custom.OnroadEventSP.EventName.speedLimitTooFast
Personality = log.LongitudinalPersonality


class Drive:
  def __init__(self, monkeypatch, kph=100, speed_lock=False, tsr=0, current=100, upcoming=70, sign=1200., personality=Personality.standard,
               vag=True, policy=Policy.combined):
    self.t = 100.
    monkeypatch.setattr(speed_limit_assist.time, "monotonic", lambda: self.t)
    params = Params()
    for key, value in (("SpeedLimitMode", int(Mode.assist)), ("SpeedLimitPolicy", int(policy))):
      params.put(key, value, block=True)
    for key, on in (("SpeedLimitAssistPredictive", True), ("IsMetric", True), ("VagStalkBehavior", vag), ("GasHoldSetSpeed", speed_lock)):
      params.put_bool(key, on, block=True)
    if tsr:
      params.put("TrafficSignRecognition", tsr, block=True)
    CP = car.CarParams(brand="volkswagen", openpilotLongitudinalControl=True, pcmCruise=False)
    CP_SP = custom.CarParamsSP(pcmCruiseSpeed=True)
    self.planner, self.card = LongitudinalPlannerSP(CP, CP_SP, None), VCruiseHelper(CP, CP_SP)
    self.card.speed_lock.clock, self.card.speed_lock.path = lambda: self.t, None
    scc = self.planner.scc
    monkeypatch.setattr(scc, "update", lambda *a: None)
    scc.vision.output_v_target = scc.map.output_v_target = 255.
    self.speed_up, self.a_model = SpeedUp(), None  # the model's own wish, None: it never holds the car back
    self.buttons, self.events, self.toggle = ButtonStateTracker(), [], 0
    self.v, self.a, self.a_cmd, self.to_sign = kph * CV.KPH_TO_MS, 0., 0., sign
    self.current, self.upcoming, self.map = current, upcoming, True
    self.personality, self.enabled, self.gas, self.brake = personality, True, False, False
    self.frame, self.sounds, self.paces, self.hardest = 0, 0, [], 0.
    self.card.v_cruise_kph = self.card.v_cruise_cluster_kph = float(kph)
    self.sm = SM()
    self.run(3.)

  @property
  def set_speed(self):
    return round(self.card.v_cruise_kph)

  @property
  def kph(self):
    return self.v * CV.MS_TO_KPH

  @property
  def early(self):
    return self.planner.early_limit.state

  def _card(self):
    CS = car.CarState(cruiseState={"available": True}, vEgo=self.v, gasPressed=self.gas)
    CS.buttonEvents = [self.events.pop(0)] if self.events else []
    self.card.update_v_cruise(CS, self.enabled, True)
    self.buttons.update(CS)

  def press(self, button):
    self.events = [ButtonEvent(type=button, pressed=True), ButtonEvent(type=button, pressed=False)]
    self.run(0.25)

  def step(self):
    self.t += DT_MDL
    for _ in range(5):
      self._card()
    sm = self.sm
    sm["carState"] = SimpleNamespace(vCruiseCluster=self.card.v_cruise_kph, vEgo=self.v, aEgo=self.a, brakePressed=self.brake, gasPressed=self.gas)
    sm["carControl"] = SimpleNamespace(enabled=self.enabled, cruiseControl=SimpleNamespace(override=self.gas))
    sm["selfdriveState"] = log.SelfdriveState.new_message(personality=self.personality).as_reader()
    if self.frame % 20 == 0:
      passed = self.to_sign <= 0.
      sm.logMonoTime["liveMapDataSP"] = self.frame + 1
      ahead = self.upcoming if not passed and self.map else 0
      here = self.upcoming if passed and self.map else self.current
      sm["liveMapDataSP"] = custom.LiveMapDataSP.new_message(speedLimit=here * CV.KPH_TO_MS, speedLimitValid=True,
                                                             speedLimitAhead=ahead * CV.KPH_TO_MS, speedLimitAheadValid=ahead > 0,
                                                             speedLimitAheadDistance=max(0., self.to_sign), roadName="A 1")
    self.planner.sla.update_buttons(self.buttons.release_toggle)
    self.planner.events_sp.clear()
    a_prev = self.a_cmd
    v_target, _ = self.planner.update_targets(sm, self.v, self.a_cmd, self.card.v_cruise_kph * CV.KPH_TO_MS)  # ty: ignore[invalid-argument-type]
    self.a_cmd = get_cruise_accel(v_target, self.v, self.a_cmd, a_prev, DT_MDL, min(A_CRUISE_MIN, self.planner.speed_limit_a_min))
    self.a_out = self.a_cmd
    if self.a_model is not None:
      sm["radarState"] = SimpleNamespace(leadOne=SimpleNamespace(present=False), leadTwo=SimpleNamespace(present=False))
      sm["carState"].leftBlinker = sm["carState"].rightBlinker = False
      sm["controlsState"] = SimpleNamespace(curvature=0.)
      sm["modelV2"] = SimpleNamespace(velocity=SimpleNamespace(x=[self.v] * len(ModelConstants.T_IDXS)), action=SimpleNamespace(shouldStop=False))
      self.speed_up.update(sm, self.enabled, self.gas, self.brake, self.v, self.card.v_cruise_kph * CV.KPH_TO_MS)
      self.a_out = self.a_cmd = min(self.a_cmd, self.speed_up.lift(sm, self.a_model, self.a_cmd, a_prev, 0., self.planner.source))
    self.a += (self.a_cmd - self.a) * DT_MDL / 0.4  # the car's delay
    self.v = max(0., self.v + self.a * DT_MDL)
    self.to_sign -= self.v * DT_MDL
    plan = Plan()
    self.planner.publish_longitudinal_plan_sp(sm, plan)  # ty: ignore[invalid-argument-type]
    self.plan = plan.msg.longitudinalPlanSP
    self.card.update_speed_limit_assist(True, self.plan)
    self.sounds += TOO_FAST in self.planner.events_sp.names
    pace = self.planner.limit_pace.pace
    if not self.paces or self.paces[-1] != pace:
      self.paces.append(pace)
    self.hardest = min(self.hardest, self.a)
    self.frame += 1

  def run(self, seconds):
    for _ in range(round(seconds / DT_MDL)):
      self.step()

  def until(self, distance):
    while self.to_sign > distance:
      self.step()

  def lock(self, kph):
    """Hold the gas until Speed Lock takes the speed"""
    self.gas = True
    for _ in range(80):
      self.v = min(self.v + 0.05, kph / 3.6)
      self.step()
    self.v = kph / 3.6
    self.gas = False
    self.run(1.)


class SM(dict):
  def __init__(self):
    super().__init__({"liveMapDataSP": custom.LiveMapDataSP.new_message(), "carStateSP": custom.CarStateSP.new_message(),
                      "selfdriveStateSP": custom.SelfdriveStateSP.new_message(), "controlsState": log.ControlsState.new_message(),
                      "customReservedRawData0": b"{}"})
    self.logMonoTime, self.valid, self.alive, self.seen, self.updated = Always(0), Always(True), Always(True), Always(False), Always(False)

  def all_checks(self, service_list=None):
    return True


class Always(dict):
  def __init__(self, value):
    super().__init__()
    self.value = value

  def __missing__(self, key):
    return self.value


class Plan:
  def send(self, _, msg):
    self.msg = messaging.log_from_bytes(msg.to_bytes())


def test_far_away_resume_is_a_step(monkeypatch):
  d = Drive(monkeypatch)
  d.until(900)
  assert d.early == Early.none
  d.press(RES)
  assert d.set_speed == 101 and d.early == Early.none


@pytest.mark.parametrize("personality", [Personality.aggressive, Personality.standard, Personality.relaxed])
def test_taken_early_brakes_gently_to_the_sign(monkeypatch, personality):
  d = Drive(monkeypatch, personality=personality)
  d.until(720)
  assert d.early == Early.none
  d.until(600)
  assert d.early == Early.available and d.plan.speedLimit.assist.earlyLimit == pytest.approx(70 / 3.6)
  d.press(RES)
  assert d.early == Early.accepted and d.set_speed == 100
  d.until(440)
  assert d.set_speed == 100 and d.kph == pytest.approx(100, abs=1)
  states = []
  while d.to_sign > 0:
    d.step()
    states.append(d.planner.sla.state)
  assert State.preActive not in states  # no question
  assert d.set_speed == 70 and 68 < d.kph < 73 and d.hardest > -0.6 and d.sounds == 0
  d.run(10.)
  assert d.set_speed == 70 and d.planner.sla.state == State.active
  assert d.paces[-2:] == [Pace.slowing, Pace.reached]


def test_taken_later_brakes_as_firm_as_needed(monkeypatch):
  d = Drive(monkeypatch, personality=Personality.aggressive)
  d.until(300)
  d.press(RES)
  d.until(0)
  assert d.set_speed == 70 and d.kph < 76 and -1.0 < d.hardest < -0.6 and d.sounds == 0


def test_without_an_answer_it_goes_on_as_before(monkeypatch):
  d = Drive(monkeypatch, upcoming=50)
  d.until(410)
  assert d.early == Early.available and d.planner.sla.state == State.active
  d.until(370)
  assert d.early == Early.none and d.planner.sla.state == State.preActive  # asks
  d.until(0)
  assert d.set_speed == 100
  d = Drive(monkeypatch, upcoming=70)  # Speed Limit Assist takes this one by itself
  d.until(0)
  assert d.set_speed == 70 and d.kph < 75 and -1.1 < d.hardest < -0.9


def test_driving_a_bit_over_the_limit_with_speed_lock(monkeypatch):
  d = Drive(monkeypatch, speed_lock=True, sign=1400.)
  assert d.planner.limit_pace.pace == Pace.reached
  d.lock(105)
  assert d.set_speed == 105 and d.planner.sla.state == State.inactive and d.planner.limit_pace.pace == Pace.none and d.sounds == 0
  d.until(600)
  assert d.early == Early.available
  d.press(RES)
  assert d.early == Early.accepted and d.set_speed == 105
  states = []
  while d.to_sign > 0:
    d.step()
    states.append(d.planner.sla.state)
  assert State.preActive not in states and d.set_speed == 70 and 68 < d.kph < 74 and d.sounds == 0


def test_one_sound_also_when_braking_firmer(monkeypatch):
  d = Drive(monkeypatch, upcoming=70, sign=100.)
  d.press(RES)  # nothing to take, Speed Limit Assist took it already
  d.v = 100 / 3.6
  d.run(1.)
  assert d.sounds == 1 and d.planner.limit_pace.pace == Pace.tooFast
  d.run(1.5)
  d.press(PLUS)
  d.run(0.5)
  d.press(MINUS)
  assert d.set_speed == 70 and d.planner.firm_brake.active
  while d.planner.firm_brake.active:
    d.step()
  d.run(5.)
  assert d.sounds == 1


@pytest.mark.parametrize("wait,expected", [(0.5, 70), (3., 71)])
def test_resume_just_after_it_was_taken(monkeypatch, wait, expected):
  d = Drive(monkeypatch)
  while d.set_speed != 70:
    d.step()
  d.run(wait)
  d.press(RES)
  assert d.set_speed == expected
  d.press(PLUS)
  assert d.set_speed == 80  # the others always work


@pytest.mark.parametrize("button,expected", [(PLUS, 110), (MINUS, 90), (SET, 99), (RES, 101)])
def test_another_button_takes_it_back(monkeypatch, button, expected):
  d = Drive(monkeypatch)
  d.until(650)
  d.press(RES)
  assert d.early == Early.accepted and d.set_speed == 100
  d.press(button)
  assert d.early != Early.accepted and d.set_speed == expected


def test_turned_off_before_the_sign(monkeypatch):
  d = Drive(monkeypatch)
  d.until(650)
  d.press(RES)
  d.map = False
  d.run(2.)
  assert d.early == Early.accepted  # the map can lose it for a moment
  d.run(3.)
  assert d.early == Early.none and d.set_speed == 100 and d.planner.limit_pace.pace != Pace.slowing


def test_turning_cruise_off_takes_it_back(monkeypatch):
  d = Drive(monkeypatch)
  d.until(650)
  d.press(RES)
  d.enabled = False
  d.run(0.5)
  assert d.early == Early.none


@pytest.mark.parametrize("kwargs", [{"vag": False}, {"vag": False, "upcoming": 120}, {"upcoming": 100}, {"kph": 60}, {"policy": Policy.car_state_only}])
def test_when_its_not_offered(monkeypatch, kwargs):
  d = Drive(monkeypatch, sign=700., **kwargs)
  seen = set()
  while d.to_sign > 0:
    d.step()
    seen.add(d.early)
  assert seen == {Early.none}


def test_a_higher_limit_taken_early(monkeypatch):
  d = Drive(monkeypatch, kph=50, current=50, upcoming=70, sign=600.)
  d.until(200)
  assert d.early == Early.none
  d.until(120)
  assert d.early == Early.available
  d.press(RES)
  assert d.early == Early.accepted and d.set_speed == 50
  d.until(40)
  assert d.set_speed == 50 and d.kph < 51
  states = []
  while d.to_sign > 0:
    d.step()
    states.append(d.planner.sla.state)
  assert State.preActive not in states and d.set_speed == 70 and d.kph < 59 and d.sounds == 0
  d.run(15.)
  assert d.set_speed == 70 and d.kph > 68 and d.planner.limit_pace.pace == Pace.reached


@pytest.mark.parametrize("personality", [Personality.relaxed, Personality.standard, Personality.aggressive])
@pytest.mark.parametrize("current,upcoming", [(30, 50), (50, 60), (50, 70), (60, 70), (70, 80), (70, 100), (80, 100), (100, 120), (120, 130)])
def test_a_higher_limit_is_reached_behind_the_sign(monkeypatch, personality, current, upcoming):
  d = Drive(monkeypatch, kph=current, current=current, upcoming=upcoming, sign=600., personality=personality)
  d.a_model = 0.
  while d.early != Early.available:
    d.step()
  d.press(RES)
  assert d.early == Early.accepted
  states, at_sign = [], None
  while d.kph < upcoming - 1. and d.to_sign > -1500.:
    d.step()
    states.append(d.planner.sla.state)
    assert d.planner.speed_limit_a_min == 0.  # nothing of a lower limit's braking
    if at_sign is None and d.to_sign <= 0.:
      at_sign = d.kph
  assert State.preActive not in states and d.set_speed == upcoming
  assert 15. <= -d.to_sign < 800. and at_sign < min(current + 8., upcoming - 4.)
  d.run(3.)
  assert d.kph <= upcoming + 1.


def test_a_higher_limit_still_asks_without_it(monkeypatch):
  d = Drive(monkeypatch, kph=50, current=50, upcoming=70, sign=600.)
  d.until(5)
  assert d.set_speed == 50 and d.planner.sla.state == State.preActive


@pytest.mark.parametrize("distance,sounds", [(260, 0), (90, 1)])
def test_the_sound_when_its_too_late(monkeypatch, distance, sounds):
  pace, v, target, d = LimitPace(), 100 / 3.6, 70 / 3.6, distance
  heard = 0
  while v > target:
    heard += pace.update(v, target, max(0., d), False)
    d -= v * DT_MDL
    v -= 1.0 * DT_MDL
  assert heard == sounds
  assert pace.pace == Pace.reached


def test_pace_in_parts_of_the_limit():
  def pace(v, target, distance=0.):
    return (lambda p: (p.update(v / 3.6, target / 3.6, distance, False), p.pace)[1])(LimitPace())

  assert [pace(v, 100) for v in (94, 96, 100, 102.9, 104, 109, 111)] == [Pace.speedingUp] + [Pace.reached] * 3 + [Pace.slowing] * 2 + [Pace.tooFast]
  assert [pace(v, 30) for v in (27.5, 28.5, 31.5, 32.5)] == [Pace.speedingUp, Pace.reached, Pace.reached, Pace.slowing]  # at least 2 km/h
  assert pace(100, 70, 600.) == Pace.slowing and pace(100, 70, 50.) == Pace.tooFast


def follow(p, *speeds, accel=0., seconds=0.05):
  for v in speeds:
    sounds = [p.update(v / 3.6, 100 / 3.6, 0., False, accel) for _ in range(round(seconds / DT_MDL))]
  return p.pace, any(sounds)


def test_the_pace_does_not_flicker():
  p = LimitPace()
  assert follow(p, 100, 103.5)[0] == Pace.slowing and follow(p, 102.5)[0] == Pace.slowing and follow(p, 101.9)[0] == Pace.reached
  assert follow(p, 102.9)[0] == Pace.reached and follow(p, 94.5)[0] != Pace.reached and follow(p, 95.5)[0] != Pace.reached
  assert follow(p, 96.1)[0] == Pace.reached


def test_speeding_up_or_held_back():
  p = LimitPace()
  assert follow(p, 70, accel=0.6, seconds=1.)[0] == Pace.speedingUp
  assert follow(p, 80, accel=0., seconds=0.5)[0] == Pace.speedingUp  # only for a moment
  assert follow(p, 80, accel=0., seconds=4.)[0] == Pace.heldBack
  assert follow(p, 80, accel=0.15, seconds=5.)[0] == Pace.heldBack
  assert follow(p, 80, accel=0.6, seconds=2.)[0] == Pace.speedingUp
  early = LimitPace()
  for _ in range(200):
    early.update(70 / 3.6, 100 / 3.6, 150., False, 0., early=True)
  assert early.pace == Pace.speedingUp  # nothing holds it back, it isn't time yet


def test_red_only_on_the_way_down_to_a_new_limit():
  p = LimitPace()
  assert follow(p, 100, 115, seconds=1.) == (Pace.slowing, False)  # overtaking or downhill
  assert follow(LimitPace(), 115, seconds=1.) == (Pace.tooFast, True)


def test_no_sound_while_the_driver_acts():
  p = LimitPace()
  assert not any(p.update(30., 20., 0., True) for _ in range(100)) and p.pace == Pace.tooFast
  assert sum(p.update(30., 20., 0., False) for _ in range(100)) == 1
  assert not p.update(0., 0., 0., False)  # Speed Limit Assist lets go for a frame
  assert not any(p.update(30., 20., 0., False) for _ in range(100))


def braking_distance(monkeypatch, *buttons):
  d = Drive(monkeypatch, upcoming=0)
  for button in buttons:
    d.press(button)
  start = d.to_sign
  while d.kph > d.set_speed + 1:
    d.step()
  return d, start - d.to_sign


def test_plus_and_minus_brake_firmer(monkeypatch):
  gentle, long_way = braking_distance(monkeypatch, MINUS, MINUS, MINUS)
  firm, short_way = braking_distance(monkeypatch, MINUS, MINUS, MINUS, PLUS, MINUS)
  assert gentle.set_speed == firm.set_speed == 70
  assert -0.77 < gentle.hardest < -0.65 and -1.32 < firm.hardest < -1.15 and short_way < 0.7 * long_way
  assert math.isclose(long_way, 290, abs_tol=35)


@pytest.mark.parametrize("personality,alone,firm", [(Personality.relaxed, 0.5, 1.0), (Personality.standard, 0.7, 1.2), (Personality.aggressive, 1.0, 1.5)])
def test_minus_brakes_as_the_personality_says(monkeypatch, personality, alone, firm):
  for buttons, expected in (((MINUS,) * 3, alone), ((MINUS, MINUS, MINUS, PLUS, MINUS), firm)):
    d = Drive(monkeypatch, upcoming=0, personality=personality)
    for button in buttons:
      d.press(button)
    assert d.planner.speed_limit_a_min == -expected
    while d.kph > 71:
      d.step()
    assert math.isclose(d.hardest, -expected, abs_tol=0.1 * expected)
    d.run(3.)
    assert d.planner.speed_limit_a_min == 0.


def test_only_the_drivers_minus_brakes_firmer():
  brake, kwargs = FirmBrake(), {"plus": False, "personality": Personality.aggressive}
  assert brake.update(True, False, 28., 28., minus=False, **kwargs) == 0.
  assert brake.update(True, False, 28., 20., minus=False, **kwargs) == 0.  # Speed Limit Assist or Speed Lock
  assert brake.update(True, False, 28., 18., minus=True, **kwargs) == -1.
  for _ in range(10):  # 0.5 s
    assert brake.update(True, False, 28., 18., minus=False, **kwargs) == -1.
  assert brake.update(True, False, 28., 15., minus=False, **kwargs) == 0.
  brake.update(True, False, 28., 12., minus=True, **kwargs)
  assert brake.update(True, True, 28., 12., minus=False, **kwargs) == 0. == brake.update(True, False, 28., 12., minus=False, **kwargs)  # gas


def test_firm_braking_goes_on_with_a_curve_ahead(monkeypatch):
  d = Drive(monkeypatch, upcoming=0)
  for button in (MINUS, MINUS, MINUS, PLUS, MINUS):
    d.press(button)
  d.planner.scc.map.output_v_target = 40 * CV.KPH_TO_MS  # Smart Cruise Control takes over
  d.run(2.)
  assert d.planner.source == custom.LongitudinalPlanSP.LongitudinalPlanSource.sccMap and d.planner.speed_limit_a_min == -1.2
  while d.kph > 69.5:
    d.step()
  assert -1.32 < d.hardest < -1.15
  d.run(2.)  # below the set speed the curve is braked for as before
  assert d.planner.speed_limit_a_min == 0. and d.a > -0.55


def test_a_curve_alone_is_braked_for_gently(monkeypatch):
  d = Drive(monkeypatch, upcoming=0)
  d.planner.scc.map.output_v_target = 60 * CV.KPH_TO_MS
  d.run(10.)
  assert d.planner.speed_limit_a_min == 0. and -0.55 < d.hardest < -0.4


@pytest.mark.parametrize("personality,firm", [(Personality.relaxed, 1.0), (Personality.standard, 1.2), (Personality.aggressive, 1.5)])
def test_turning_cruise_on_far_above_the_set_speed(monkeypatch, personality, firm):
  d = Drive(monkeypatch, upcoming=0, personality=personality)
  d.enabled = False
  d.run(1.)
  for _ in range(7):
    d.press(MINUS)
  assert d.set_speed == 30 and d.planner.speed_limit_a_min == 0.
  d.v, d.enabled, start = 81.5 / 3.6, True, d.to_sign
  d.step()
  assert d.planner.speed_limit_a_min == -firm
  while start - d.to_sign < 221:
    d.step()
  assert d.kph < 36 and math.isclose(d.hardest, -firm, abs_tol=0.1 * firm)
  d.run(8.)
  assert d.planner.speed_limit_a_min == 0. and d.kph < 33


def test_what_changes_the_braking_after_turning_it_on():
  kwargs = {"plus": False, "minus": False, "personality": Personality.relaxed}

  def resumed(over=15.):
    brake = FirmBrake()
    brake.update(False, False, 25., 20., **kwargs)
    return brake, brake.update(True, False, 25., 25. - over / 3.6, **kwargs)

  assert resumed(8.)[1] == 0. and resumed(12.)[1] == -1.  # only far above it
  brake, _ = resumed()
  for _ in range(20):
    assert brake.update(True, False, 25., 25. - 15 / 3.6, **kwargs) == -1.
  assert brake.update(True, False, 25., 15., plus=False, minus=True, personality=Personality.relaxed) == -1.  # even lower
  assert brake.update(True, False, 25., 16., **kwargs) == 0.  # higher
  for change in ((True, True), (False, False)):  # gas, cruise off
    brake, _ = resumed()
    assert brake.update(*change, 25., 20., **kwargs) == 0.
  brake, _ = resumed()
  brake.update(True, True, 25., 20., **kwargs)
  assert brake.update(True, False, 25., 20., **kwargs) == 0.


def test_what_ends_the_firm_braking(monkeypatch):
  def firm(*buttons):
    d = Drive(monkeypatch, upcoming=0)
    for button in (MINUS, MINUS, MINUS, *buttons):
      d.press(button)
    return d

  assert firm(PLUS, MINUS).planner.firm_brake.active
  assert not firm(PLUS, MINUS, MINUS).planner.firm_brake.active
  assert not firm(PLUS).planner.firm_brake.active and not firm().planner.firm_brake.active
  d = firm(PLUS)
  d.run(2.5)
  d.press(MINUS)
  assert not d.planner.firm_brake.active  # too late, a new set speed
  d = firm(PLUS, MINUS)
  d.gas = True
  d.run(0.1)
  d.gas = False
  d.run(0.1)
  assert not d.planner.firm_brake.active


@pytest.mark.parametrize("button,expected", [(RES, 50), (PLUS, 70), (MINUS, 50), (SET, 59)])
@pytest.mark.parametrize("limit", [30, 50])
def test_only_resume_takes_the_limit(monkeypatch, button, expected, limit):
  d = Drive(monkeypatch, kph=60, current=60, upcoming=limit, sign=200.)
  while d.planner.sla.state != State.preActive:
    d.step()
  d.run(0.5)
  assert d.set_speed == 60
  d.press(button)
  d.run(0.5)
  taken = button == RES or (button == MINUS and limit == 50)  # the driver's step is just the limit
  assert d.set_speed == (limit if button == RES else expected)
  assert d.planner.sla.state == (State.active if taken else State.inactive)
  d.run(10.)
  assert d.set_speed == (limit if button == RES else expected) and d.planner.sla.state != State.preActive

import pytest

from openpilot.cereal import custom
from opendbc.car.structs import car
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.selfdrive.car.cruise import V_CRUISE_UNSET, VCruiseHelper
from openpilot.sunnypilot.selfdrive.car.vag_stalk import (distance_button_released, migrate, separate_distance_buttons_enabled, step_personality,
                                                           vag_stalk_enabled)

ButtonEvent = car.CarState.ButtonEvent
B = ButtonEvent.Type
PLUS, MINUS, RES, SET = B.accelCruise, B.decelCruise, B.resumeCruise, B.setCruise
AssistState = custom.LongitudinalPlanSP.SpeedLimit.AssistState


class Car:
  """The parts of card and selfdrived that matter here: SET/RESUME turn cruise on when released"""
  def __init__(self, kph=0., vag=True, custom_steps=None):
    params = Params()
    params.put_bool("VagStalkBehavior", vag, block=True)
    params.put_bool("CustomAccIncrementsEnabled", custom_steps is not None, block=True)
    if custom_steps:
      params.put("CustomAccShortPressIncrement", custom_steps[0], block=True)
      params.put("CustomAccLongPressIncrement", custom_steps[1], block=True)
    CP = car.CarParams(brand="volkswagen", openpilotLongitudinalControl=True, pcmCruise=False)
    self.helper = VCruiseHelper(CP, custom.CarParamsSP(pcmCruiseSpeed=True))
    self.kph, self.gas, self.enabled = kph, False, False
    self.frames(5)

  def frame(self, *events, available=True):
    CS = car.CarState(cruiseState={"available": available}, vEgo=self.kph * CV.KPH_TO_MS, standstill=self.kph == 0, gasPressed=self.gas)
    CS.buttonEvents = list(events)
    self.helper.update_v_cruise(CS, self.enabled, True)
    if not self.enabled and any(e.type in (SET, RES) and not e.pressed for e in events):
      self.enabled = True
      self.helper.initialize_v_cruise(CS, 0)

  def frames(self, n):
    for _ in range(n):
      self.frame()

  def press(self, button, frames=10):
    self.frame(ButtonEvent(type=button, pressed=True))
    self.frames(frames - 1)
    self.frame(ButtonEvent(type=button, pressed=False))
    self.frames(5)
    return self.v

  @property
  def v(self):
    return self.helper.v_cruise_kph


def engaged(set_kph, kph=None, **kwargs):
  c = Car(kph=set_kph, **kwargs)
  c.press(SET)
  c.kph = set_kph if kph is None else kph
  assert c.enabled and c.v == set_kph
  return c


def test_preselect_at_a_standstill_then_resume():
  c = Car()
  assert [c.press(PLUS) for _ in range(4)] == [30, 40, 50, 60]
  assert c.press(MINUS) == 50 and not c.enabled
  assert c.press(RES) == 50 and c.enabled


def test_preselect_starts_at_the_current_speed():
  assert Car(kph=87).press(PLUS) == 90
  assert Car(kph=87).press(MINUS) == 80


def test_set_ignores_the_preselected_speed():
  c = Car(kph=73)
  c.press(PLUS)
  c.press(PLUS)
  assert c.v == 90 and c.press(SET) == 73


def test_first_resume_takes_the_current_speed():
  c = Car(kph=73)
  assert c.v == V_CRUISE_UNSET and c.press(RES) == 73 and c.enabled


def test_preselect_after_the_brake():
  c = engaged(100)
  c.enabled = False
  c.frames(5)
  assert c.press(PLUS) == 110 and c.press(RES) == 110


def test_steps_while_engaged():
  c = engaged(87)
  assert c.press(RES) == 88
  assert c.press(SET) == 87
  assert c.press(PLUS) == 90 and c.press(PLUS) == 100
  assert c.press(MINUS) == 90


def test_custom_steps():
  c = engaged(82, custom_steps=(2, 5))
  assert c.press(RES) == 84 and c.press(SET) == 82
  assert c.press(PLUS) == 85 and c.press(PLUS) == 90


@pytest.mark.parametrize("is_on", [True, False])
def test_holding_repeats(is_on):
  c = engaged(60) if is_on else Car(kph=60)
  assert c.press(PLUS, frames=175) == 90  # 0.5, 1.0 and 1.5 s, nothing more on release
  c.frames(200)
  assert c.v == 90


def test_holding_small_steps():
  assert engaged(60).press(RES, frames=175) == 63


def test_holding_resume_to_engage_does_not_step():
  c = Car(kph=60)
  c.press(PLUS)
  assert c.press(RES, frames=175) == 70


def test_set_takes_the_current_speed_when_much_slower():
  c = engaged(100, kph=80)
  assert c.press(SET) == 80 and c.press(SET) == 79


def test_set_ignores_small_differences():
  assert engaged(100, kph=97).press(SET) == 99


def test_set_and_resume_do_nothing_at_a_standstill():
  c = engaged(50, kph=0)
  assert c.press(RES) == 50 and c.press(SET) == 50
  assert c.press(PLUS) == 60


def test_gas_pressed():
  c = engaged(50, kph=70)
  c.gas = True
  assert c.press(SET) == 70


def test_limits():
  assert engaged(140).press(PLUS, frames=300) == 145
  assert engaged(40).press(MINUS, frames=300) == 30


def test_below_the_minimum_after_a_low_speed_limit():
  c = engaged(50)
  c.helper.v_cruise_kph = 20.
  assert c.press(MINUS) == 20 and c.press(RES) == 21 and c.press(PLUS) == 30


@pytest.mark.parametrize("release_seen", [False, True])
def test_release_missed_while_cruise_isnt_available(release_seen):
  c = Car(kph=50)
  c.frame(ButtonEvent(type=PLUS, pressed=True))
  c.frames(20)
  c.frame(available=False)
  c.frame(*([ButtonEvent(type=PLUS, pressed=False)] if release_seen else []), available=False)
  c.frames(500)
  assert c.v == V_CRUISE_UNSET
  assert c.press(PLUS) == 60


def test_main_switch_off_forgets_the_speed():
  c = Car()
  c.press(PLUS)
  c.frame(available=False)
  assert c.v == V_CRUISE_UNSET


@pytest.mark.parametrize("button,plus,change", [(RES, True, 0), (RES, False, 0), (PLUS, True, 10), (PLUS, False, 10),
                                                (SET, True, -1), (SET, False, -1), (MINUS, True, -10), (MINUS, False, -10)])
def test_only_resume_answers_about_a_speed_limit(button, plus, change):
  c = engaged(80)
  c.helper.sla_state = c.helper.prev_sla_state = AssistState.preActive
  c.helper.req_plus, c.helper.req_minus = plus, not plus
  assert c.press(button) == 80 + change


def test_off_is_unchanged():
  c = Car(kph=87, vag=False)
  assert c.press(PLUS) == V_CRUISE_UNSET
  c = engaged(87, vag=False)
  assert c.press(RES) == 87 and c.press(SET) == 87 and c.press(PLUS) == 88


def test_distance_buttons():
  AGGRESSIVE, STANDARD, RELAXED = range(3)
  FURTHER, CLOSER = B.altButton2, B.gapAdjustCruise

  def release(button, personality, pressed=False):
    return step_personality(car.CarState(buttonEvents=[ButtonEvent(type=button, pressed=pressed)]), personality)

  assert release(FURTHER, AGGRESSIVE) == STANDARD and release(FURTHER, STANDARD) == RELAXED
  assert release(CLOSER, RELAXED) == STANDARD and release(CLOSER, STANDARD) == AGGRESSIVE
  assert release(FURTHER, RELAXED) == RELAXED and release(CLOSER, AGGRESSIVE) == AGGRESSIVE  # no wrap around
  assert release(FURTHER, STANDARD, pressed=True) is None and release(PLUS, STANDARD) is None


def test_distance_buttons_as_sent_by_the_car():
  # measured on a Skoda Octavia Mk3 RS: DISTANCE + sends 2, DISTANCE - sends 1
  from types import SimpleNamespace
  from opendbc.car.volkswagen.carstate import CarState
  from opendbc.car.volkswagen.interface import CarInterface
  from opendbc.car.volkswagen.values import CAR, CarControllerParams

  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  buttons = CarControllerParams(CP).BUTTONS
  cs = SimpleNamespace(button_states={b.event_type: False for b in buttons})

  def events(gap):
    values = dict.fromkeys([b.can_msg for b in buttons], 0) | {"GRA_Verstellung_Zeitluecke": gap}
    sent = CarState.create_button_events(cs, SimpleNamespace(vl={"GRA_ACC_01": values}), buttons)  # ty: ignore[invalid-argument-type]
    return [(str(e.type), e.pressed) for e in sent]

  assert [events(v) for v in (2, 0, 1, 0)] == [[("altButton2", True)], [("altButton2", False)], [("gapAdjustCruise", True)], [("gapAdjustCruise", False)]]
  assert [events(v) for v in (3, 0)] == [[("gapAdjustCruise", True)], [("gapAdjustCruise", False)]]  # a single button, not measured


@pytest.mark.parametrize("brand,op_long,pcm", [("toyota", True, False), ("volkswagen", False, False), ("volkswagen", True, True)])
def test_only_for_vag_with_openpilot_longitudinal(brand, op_long, pcm):
  params = Params()
  params.put_bool("VagStalkBehavior", True, block=True)
  assert not vag_stalk_enabled(car.CarParams(brand=brand, openpilotLongitudinalControl=op_long, pcmCruise=pcm), params)


def test_only_on_mqb():
  from opendbc.car import Bus
  from opendbc.car.volkswagen.interface import CarInterface
  from opendbc.car.volkswagen.values import CAR
  from openpilot.sunnypilot.selfdrive.selfdrived.standstill_brake_alert import standstill_brake_alert_enabled

  params = Params()
  for key in ("VagStalkBehavior", "StandstillBrakeAlert"):
    params.put_bool(key, True, block=True)
  mqb = {}
  for platform in CAR:
    CP = CarInterface.get_non_essential_params(platform)
    CP.openpilotLongitudinalControl, CP.pcmCruise = True, False
    mqb[platform] = vag_stalk_enabled(CP, params)
    assert standstill_brake_alert_enabled(CP, params) == (platform.config.dbc_dict[Bus.pt] in ("vw_mqb", "vw_pq"))
    assert mqb[platform] == (platform.config.dbc_dict == {"pt": "vw_mqb"})
  assert mqb[CAR.SKODA_OCTAVIA_MK3] and mqb[CAR.VOLKSWAGEN_GOLF_MK7] and not all(mqb.values())
  assert not standstill_brake_alert_enabled(car.CarParams(brand="toyota", openpilotLongitudinalControl=True), params)


@pytest.mark.parametrize("mode,on,separate", [(None, False, False), (0, False, False), (1, True, False), (2, True, True)])
def test_modes(mode, on, separate):
  params = Params()
  params.remove("VagStalkBehavior")
  if mode is not None:
    params.put("VagStalkBehavior", mode, block=True)
  CP = car.CarParams(brand="volkswagen", openpilotLongitudinalControl=True)
  assert (vag_stalk_enabled(CP, params), separate_distance_buttons_enabled(CP, params)) == (on, separate)


@pytest.mark.parametrize("buttons,separate,expected", [(True, True, 2), (True, False, 1), (False, True, 0), (None, True, None)])
def test_the_old_distance_setting_is_kept(buttons, separate, expected):
  params = Params()
  params.remove("VagStalkBehavior")
  if buttons is not None:
    params.put_bool("VagStalkBehavior", buttons, block=True)  # as it was stored before
  params.put_bool("MqbSeparateDistanceButtons", separate, block=True)
  for _ in range(2):
    migrate(params)
    assert params.get("VagStalkBehavior") == expected and params.get("MqbSeparateDistanceButtons") is None


def test_every_distance_button_cycles_without_it():
  def released(button, pressed=False):
    return distance_button_released(car.CarState(buttonEvents=[ButtonEvent(type=button, pressed=pressed)]))

  assert released(B.gapAdjustCruise) and released(B.altButton2)
  assert not released(B.altButton2, pressed=True) and not released(PLUS) and not distance_button_released(car.CarState())

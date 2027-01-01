from types import SimpleNamespace as NS

import pytest

from opendbc.can import CANPacker, CANParser
from opendbc.car import structs
from opendbc.car.structs import car
from opendbc.car.volkswagen.carcontroller import CarController
from opendbc.car.volkswagen.carstate import CarState
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.mqbcan import ACC_TEXT_PRESS_BRAKE, create_acc_hud_control
from opendbc.car.volkswagen.values import CAR, VolkswagenFlags
from opendbc.sunnypilot.car.volkswagen.brake_prompt import BrakePrompt
from opendbc.sunnypilot.car.volkswagen.values import VolkswagenFlagsSP
from openpilot.common.params import Params
from openpilot.sunnypilot.selfdrive.car.interfaces import _initialize_brake_prompt

Alert = car.CarControl.HUDControl.VisualAlert
Long = car.CarControl.Actuators.LongControlState
FLAG = int(VolkswagenFlagsSP.BRAKE_PROMPT)


def ask(prompt=None, kph=4., lead_kph=0., d=5., lead=True, active=True, state=Long.pid, alert=Alert.none, **car_state):
  prompt = prompt or BrakePrompt(NS(flags=FLAG))
  out = {"vEgo": kph / 3.6, "standstill": False, "brakePressed": False, "gasPressed": False, "parkingBrake": False} | car_state
  CC = NS(longActive=active, hudControl=NS(visualAlert=alert), actuators=NS(longControlState=state))
  return prompt.update(NS(out=NS(**out)), CC, NS(leadOne=NS(status=lead, dRel=d, vLead=lead_kph / 3.6)))


def test_creeping_up_to_a_standing_car():
  assert ask() and ask(kph=4.9)
  assert not ask(kph=5.1) and not ask(kph=30.)
  assert not ask(lead_kph=5.) and not ask(lead=False) and not ask(d=30.)


def test_stopping_without_a_car_ahead():
  assert ask(lead=False, state=Long.stopping) and ask(kph=0., lead=False, standstill=True)


def test_the_driver_or_something_more_important():
  assert not ask(active=False)
  for pedal in ("brakePressed", "gasPressed", "parkingBrake"):
    assert not ask(**{pedal: True})
  assert not ask(alert=Alert.steerRequired) and not ask(alert=Alert.ldw)
  assert not ask(BrakePrompt(NS(flags=0)))


def test_it_doesnt_flicker():
  prompt = BrakePrompt(NS(flags=FLAG))
  assert ask(prompt, kph=4.9) and ask(prompt, kph=5.5, lead_kph=2.5) and not ask(prompt, kph=6.1) and not ask(prompt, kph=5.5)
  assert ask(prompt) and not ask(prompt, lead_kph=4.)  # drives off


@pytest.mark.parametrize("show", [True, False])
def test_the_message(show):
  parser = CANParser("vw_mqb", [("ACC_02", 0)], 0)
  parser.update([(1, [create_acc_hud_control(CANPacker("vw_mqb"), 0, 3, 50., 8, 1, press_brake=show)])])
  acc = parser.vl["ACC_02"]
  assert acc["ACC_Texte_Primaeranz"] == (58 if show else 0) and acc["ACC_Display_Prio"] == (1 if show else 3)
  assert acc["ACC_Status_Anzeige"] == 3 and acc["ACC_Anzeige_Zeitluecke"] == 0 and acc["ACC_Akustik_02"] == 0


@pytest.mark.parametrize("on,longitudinal,flags,expected", [(True, True, 0, True), (False, True, 0, False), (True, False, 0, False),
                                                            (True, True, VolkswagenFlags.PQ, False), (True, True, VolkswagenFlags.MEB, False)])
def test_setting(on, longitudinal, flags, expected):
  params = Params()
  params.put_bool("StandstillBrakeAlert", on, block=True)
  CP_SP = structs.CarParamsSP()
  _initialize_brake_prompt(car.CarParams(brand="volkswagen", flags=int(flags), openpilotLongitudinalControl=longitudinal), CP_SP, params)
  assert bool(CP_SP.flags & FLAG) == expected


def test_the_car_controller():
  CP = CarInterface.get_non_essential_params(CAR.SKODA_OCTAVIA_MK3)
  CP.openpilotLongitudinalControl = True
  CP_SP = CarInterface.get_non_essential_params_sp(CP, CAR.SKODA_OCTAVIA_MK3)
  ci = CarInterface(CP, CP_SP)
  CP_SP.flags |= FLAG  # set after the car interface was made
  assert isinstance(ci.CS, CarState) and isinstance(ci.CC, CarController)
  ci.CS.out = car.CarState(vEgo=1.).as_reader()
  ci.CS.gra_stock_values, ci.CS.ldw_stock_values = {"COUNTER": 0}, {}
  parser = CANParser("vw_mqb", [("ACC_02", 0)], ci.CC.CAN.pt)
  CC = car.CarControl.new_message(enabled=True, longActive=True)
  CC.actuators.longControlState = "pid"
  CC_SP = structs.CarControlSP()
  seen = []
  for i in range(100):
    CC_SP.leadOne = structs.LeadData(status=True, dRel=4., vLead=0. if i < 50 else 2.)
    _, msgs = ci.apply(CC.as_reader(), CC_SP, i * 10_000_000)
    parser.update([(i * 10_000_000 + 1, msgs)])
    seen.append(parser.vl["ACC_02"]["ACC_Texte_Primaeranz"])
  assert set(seen[10:50]) == {ACC_TEXT_PRESS_BRAKE} and set(seen[60:]) == {0}

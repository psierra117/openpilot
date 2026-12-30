from types import SimpleNamespace

import pytest

from opendbc.car import structs
from openpilot.cereal import custom, log, messaging
from openpilot.selfdrive.selfdrived.alertmanager import AlertManager
from openpilot.selfdrive.selfdrived.events import ET, Events
from openpilot.selfdrive.selfdrived.selfdrived import SelfdriveD
from openpilot.selfdrive.selfdrived.state import StateMachine
from openpilot.sunnypilot.selfdrive.selfdrived.events import EVENTS_SP, EventsSP
from openpilot.sunnypilot.selfdrive.selfdrived.standstill_brake_alert import press_brake, resume_blocked

EventName = log.OnroadEvent.EventName


def car(**kwargs):
  return SimpleNamespace(**{'standstill': False, 'vEgo': 0.3, 'brakePressed': False, 'gasPressed': False, 'parkingBrake': False, **kwargs})


def long_control(state):
  """A real message, as in selfdrived"""
  msg = messaging.new_message('controlsState')
  msg.controlsState.longControlState = state
  return msg.as_reader().controlsState.longControlState


@pytest.mark.parametrize("state,kwargs,expected", [
  ('stopping', {}, True), ('stopping', {'standstill': True, 'vEgo': 0.}, True), ('pid', {'standstill': True}, True),
  ('pid', {}, False),  # creeping behind another car
  ('stopping', {'vEgo': 5.}, False),
  *(('stopping', {'standstill': True, pedal: True}, False) for pedal in ('brakePressed', 'gasPressed', 'parkingBrake')),
])
def test_while_stopping(state, kwargs, expected):
  assert press_brake(car(**kwargs), True, long_control(state)) == expected
  assert not press_brake(car(**kwargs), False, long_control(state))


def test_resume_only_when_moving_or_with_gas():
  assert resume_blocked(car(standstill=True)) and resume_blocked(car(standstill=True, brakePressed=True))
  assert not resume_blocked(car()) and not resume_blocked(car(standstill=True, gasPressed=True))


@pytest.mark.parametrize("standstill,gas,toggle,engages", [(True, False, True, False), (True, True, True, True), (False, False, True, True),
                                                             (True, False, False, True)])
def test_selfdrived_refuses_and_says_why(mocker, standstill, gas, toggle, engages):
  """selfdrived's own functions, with everything around them replaced"""
  CS = structs.CarState(standstill=standstill, gasPressed=gas, canValid=True, brakePressed=standstill and not gas)
  sd = mocker.MagicMock()
  sd.enabled, sd.events, sd.events_sp, sd.state_machine, sd.AM = False, Events(), EventsSP(), StateMachine(), AlertManager()
  sd.standstill_brake_alert_enabled, sd.resume_blocked, sd.personality = toggle, False, 1
  sd.sm.frame = 100
  sd.events.add(EventName.buttonEnable)
  SelfdriveD.update_standstill(sd, CS)
  sd.enabled, sd.active = sd.state_machine.update(sd.events)
  assert sd.enabled == engages
  SelfdriveD.update_alerts(sd, CS)
  assert (sd.AM.current_alert.alert_type == "standstillResumeBlocked/noEntry") == (not engages)


def test_only_shown_while_engaged():
  assert list(EVENTS_SP[custom.OnroadEventSP.EventName.standstillPressBrake]) == [ET.WARNING]

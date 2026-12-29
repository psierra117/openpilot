from types import SimpleNamespace

import pytest

from openpilot.cereal import custom, log
from openpilot.selfdrive.selfdrived.events import ET, Events
from openpilot.selfdrive.selfdrived.state import StateMachine
from openpilot.sunnypilot.selfdrive.selfdrived.events import EVENTS_SP
from openpilot.sunnypilot.selfdrive.selfdrived.standstill_brake_alert import StandstillBrakeAlert

EventName = log.OnroadEvent.EventName
State = log.SelfdriveState.OpenpilotState


def car(**kwargs):
  return SimpleNamespace(**{'standstill': True, 'brakePressed': False, 'gasPressed': False, 'parkingBrake': False, **kwargs})


def run(alert, seconds, engaged=True, **kwargs):
  return [alert.update(car(**kwargs), engaged) for _ in range(round(seconds * 100))]


def test_after_one_and_a_half_seconds():
  out = run(StandstillBrakeAlert(), 3.0)
  assert out.index(True) == 149 and all(out[149:])


@pytest.mark.parametrize("kwargs", [{'brakePressed': True}, {'gasPressed': True}, {'parkingBrake': True}, {'standstill': False}, {'engaged': False}])
def test_ends_and_starts_over(kwargs):
  alert = StandstillBrakeAlert()
  assert run(alert, 2.0)[-1]
  assert not any(run(alert, 5.0, **kwargs))
  assert not any(run(alert, 1.4))


def test_only_shown_while_engaged():
  assert list(EVENTS_SP[custom.OnroadEventSP.EventName.standstillPressBrake]) == [ET.WARNING]


def test_resume_with_the_brake_held_waits_for_the_brake():
  # what the driver does after the alert: brake (disengages), press resume with the brake held, let go of the brake
  sm = StateMachine()

  def step(*names):
    events = Events()
    for name in names:
      events.add(name)
    return sm.update(events)

  sm.state = State.enabled
  assert step(EventName.pedalPressed, EventName.preEnableStandstill) == (False, False)
  assert step(EventName.preEnableStandstill) == (False, False)
  assert step() == (False, False)  # letting go of the brake alone never re-engages
  assert step(EventName.buttonEnable, EventName.preEnableStandstill) == (True, False)
  assert step(EventName.preEnableStandstill) == (True, False)
  assert step() == (True, True)

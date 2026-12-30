from types import SimpleNamespace

import pytest

from openpilot.selfdrive.ui.sunnypilot.mici.onroad import speed_limit_ahead as sign_module
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.speed_limit_ahead import UpcomingLimit, format_distance


@pytest.mark.parametrize("meters,metric,imperial", [(3, "10 m", "50 ft"), (84, "80 m", "300 ft"), (290, "300 m", "950 ft"),
                                                    (480, "500 m", "0.3 mi"), (1240, "1.2 km", "0.8 mi")])
def test_format_distance(meters, metric, imperial):
  assert format_distance(meters, True) == metric and format_distance(meters, False) == imperial


def map_data(limit, distance):
  return SimpleNamespace(speedLimitAhead=limit, speedLimitAheadValid=limit > 0, speedLimitAheadDistance=distance)


def test_counts_down_and_hides_behind_the_sign():
  u = UpcomingLimit()
  assert not u.valid
  u.update(0.05, 20., map_data(14., 100.))
  for _ in range(20):
    u.update(0.05, 20.)
  assert u.valid and u.distance == pytest.approx(80.)
  for _ in range(4):
    for _ in range(20):
      u.update(0.05, 20.)
    u.update(0., 20., map_data(14., abs(u.distance)))
  u.update(0., 20., map_data(14., 60.))  # still the same sign, now behind the car
  assert not u.valid
  u.update(0., 20., map_data(8., 300.))
  assert u.valid


def test_hides_without_map_updates():
  u = UpcomingLimit()
  u.update(0.05, 20., map_data(14., 500.))
  for _ in range(80):
    u.update(0.05, 20.)
  assert not u.valid


def test_an_error_turns_only_the_sign_off(mocker):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  sign = sign_module.SpeedLimitAheadSign()
  mocker.patch.object(sign_module.rl, "get_frame_time", return_value=0.05)
  sign.update()  # with the real ui_state messages
  assert not sign._broken
  mocker.patch.object(sign, "_render", side_effect=AttributeError)
  sign.render(None, False, None)
  assert sign._broken
  sign.update()


@pytest.mark.parametrize("toggle,asking,limit,expected", [
  (True, False, 14., ("50", "300 m")), (False, False, 14., None),
  (False, True, 14., ("50", "300 m")),  # asks for the next limit
  (False, True, 27.8, ("100", "")), (True, True, 27.8, ("100", "")),  # asks for the current one, another is ahead
])
def test_what_it_shows(mocker, toggle, asking, limit, expected):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex"):
    mocker.patch.object(sign_module.rl, name)
  resolver = SimpleNamespace(speedLimitLast=limit)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=toggle, sm={
    "selfdriveState": SimpleNamespace(alertType="speedLimitPreActive/warning" if asking else ""),
    "longitudinalPlanSP": SimpleNamespace(speedLimit=SimpleNamespace(resolver=resolver))}))
  sign = sign_module.SpeedLimitAheadSign()
  sign._upcoming.update(0.05, 0., map_data(14., 300.))
  draw_text = mocker.Mock()
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), asking, draw_text)
  assert not sign._broken
  assert sign_module.rl.draw_circle_v.called == (expected is not None)
  if expected is not None:
    assert (sign._limit_text, sign._distance_text) == expected and draw_text.called == bool(expected[1])


def taken_messages(state, limit, event="", source=2):
  return {"selfdriveState": SimpleNamespace(alertType=event), "longitudinalPlanSP": SimpleNamespace(speedLimit=SimpleNamespace(
    resolver=SimpleNamespace(speedLimitLast=limit, source=source), assist=SimpleNamespace(state=state), camera=SimpleNamespace(offerId=0)))}


def test_a_limit_taken_over_is_new_for_a_few_seconds():
  taken, State = sign_module.TakenLimit(), sign_module.State
  taken.update(taken_messages(State.active, 20., "speedLimitActive/warning"), 100.)
  assert taken.new(104.9) and taken.is_limit(20.) and not taken.is_limit(22.)
  taken.update(taken_messages(State.active, 20., "speedLimitActive/warning"), 104.9)
  assert not taken.new(105.1) and taken.is_limit(20.)  # the glow stays while the sign is there
  taken.update(taken_messages(State.active, 25., "speedLimitActive/warning"), 106.)  # the next one during the event
  assert taken.new(110.)
  taken.update(taken_messages(State.inactive, 25.), 107.)  # the driver chose another speed
  assert not taken.new(107.) and not taken.is_limit(25.)


@pytest.mark.parametrize("state,glows", [("active", True), ("adapting", True), ("preActive", False), ("inactive", False)])
def test_the_glow(mocker, state, glows):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex", "draw_triangle_fan"):
    mocker.patch.object(sign_module.rl, name)
  glow = mocker.patch.object(sign_module, "draw_glow")
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
  sm = taken_messages(getattr(sign_module.State, state), 100 / 3.6, "speedLimitActive/warning" if glows else "")
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, sm=sm, tsr_mode=0, speed_limit_mode=3))
  sign = sign_module.SpeedLimitAheadSign()
  sign._taken.update(sm, 100.)
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken and glow.called == glows and (sign._limit_text == "100") == glows


def test_the_sign_replaces_the_text(mocker):
  from openpilot.selfdrive.ui.mici.onroad import alert_renderer
  mocker.patch.object(alert_renderer, "ui_state", SimpleNamespace(sm=taken_messages(0, 0., "speedLimitChanged/warning")))
  for event, text in (("speedLimitChanged/warning", False), ("speedLimitActive/warning", False), ("speedLimitPreActive/warning", True)):
    mocker.patch.object(alert_renderer, "get_alert", return_value=SimpleNamespace(alert_type=event))
    assert (alert_renderer.get_shown_alert() is not None) == text

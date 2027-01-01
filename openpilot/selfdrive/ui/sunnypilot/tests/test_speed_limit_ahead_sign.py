from types import SimpleNamespace

import pytest

from openpilot.cereal import messaging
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
  sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, None)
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
  assert sign_module.rl.draw_circle_v.called == (expected is not None)  # ty: ignore[missing-attribute]
  if expected is not None:
    assert (sign._limit_text, sign._distance_text) == expected and draw_text.called == bool(expected[1])


def taken_messages(state, limit, event="", source=2):
  return {"selfdriveState": SimpleNamespace(alertType=event), "longitudinalPlanSP": SimpleNamespace(speedLimit=SimpleNamespace(
    resolver=SimpleNamespace(speedLimitLast=limit, speedLimit=limit, source=source), assist=SimpleNamespace(state=state, pace=0, early=0, earlyLimit=0.),
    camera=SimpleNamespace(offerId=0)))}


@pytest.mark.parametrize("state,glows", [("active", True), ("adapting", True), ("preActive", False), ("inactive", False)])
def test_the_glow(mocker, state, glows):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex", "draw_triangle_fan"):
    mocker.patch.object(sign_module.rl, name)
  glow = mocker.patch.object(sign_module, "draw_glow")
  sm = taken_messages(getattr(sign_module.State, state), 100 / 3.6, "")
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, sm=sm, tsr_mode=0, speed_limit_mode=3))
  sign = sign_module.SpeedLimitAheadSign()
  sign._taken.update(sm)
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken and glow.called == glows and sign._limit_text == "100"  # it stays, only the glow says that it counts


def test_the_sign_replaces_the_text(mocker):
  from openpilot.selfdrive.ui.mici.onroad import alert_renderer
  mocker.patch.object(alert_renderer, "ui_state", SimpleNamespace(sm=taken_messages(0, 0., "speedLimitChanged/warning")))
  for event, text in (("speedLimitChanged/warning", False), ("speedLimitActive/warning", False), ("speedLimitPreActive/warning", True)):
    mocker.patch.object(alert_renderer, "get_alert", return_value=SimpleNamespace(alert_type=event))
    assert (alert_renderer.get_shown_alert() is not None) == text


@pytest.mark.parametrize("early,pace,color,res", [("available", "none", None, True), ("accepted", "slowing", "YELLOW_GLOW", False),
                                                  ("accepted", "tooFast", "RED_GLOW", False), ("accepted", "speedingUp", "BLUE_GLOW", False),
                                                  ("accepted", "reached", "GREEN_GLOW", False),
                                                  ("none", "none", None, None)])
def test_the_next_limit_can_be_taken_early(mocker, early, pace, color, res):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex", "draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex"):
    mocker.patch.object(sign_module.rl, name)
  glow = mocker.patch.object(sign_module, "draw_glow")
  sm = taken_messages(sign_module.State.active, 100 / 3.6)
  assist = sm["longitudinalPlanSP"].speedLimit.assist
  assist.early, assist.pace, assist.earlyLimit = getattr(sign_module.EarlyState, early), getattr(sign_module.Pace, pace), 70 / 3.6
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, sm=sm, tsr_mode=2, speed_limit_mode=3))
  sign = sign_module.SpeedLimitAheadSign()
  sign._upcoming.update(0.05, 0., map_data(70 / 3.6, 600.))
  sign._taken.update(sm)
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken and sign._limit_text == "100"
  assert (sign._next_limit == pytest.approx(70 / 3.6)) == (early != "none")  # beside the current one
  glows = {call.args[0].x: call.args[3] for call in glow.call_args_list}
  assert glows.pop(min(glows)) == sign_module.GREEN_GLOW  # the current one keeps its color
  assert list(glows.values()) == ([getattr(sign_module, color)] if color else [])
  assert any(c.args[1] == "RES" for c in sign_module.rl.draw_text_ex.call_args_list) == bool(res)  # ty: ignore[missing-attribute]


@pytest.mark.parametrize("pace,color", [("reached", "GREEN_GLOW"), ("slowing", "YELLOW_GLOW"), ("tooFast", "RED_GLOW"), ("speedingUp", "BLUE_GLOW"),
                                        ("heldBack", "WHITE_GLOW")])
def test_the_colors(pace, color):
  assert sign_module.glow_color(getattr(sign_module.Pace, pace)) == getattr(sign_module, color)
  message = messaging.new_message("longitudinalPlanSP").longitudinalPlanSP
  message.speedLimit.assist.pace = pace
  assert sign_module.glow_color(message.as_reader().speedLimit.assist.pace) == getattr(sign_module, color)


@pytest.mark.parametrize("mode,known,ahead,expected", [(3, 50, 0, "50"), (1, 50, 0, "50"), (0, 50, 0, ""), (3, 0, 0, ""), (3, 0, 70, "70")])
def test_the_current_limit_is_always_shown(mocker, mode, known, ahead, expected):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex"):
    mocker.patch.object(sign_module.rl, name)
  glow = mocker.patch.object(sign_module, "draw_glow")
  sm = taken_messages(sign_module.State.inactive, known / 3.6)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=True, sm=sm, tsr_mode=0, speed_limit_mode=mode))
  sign = sign_module.SpeedLimitAheadSign()
  sign._taken.update(sm)
  if ahead:
    sign._upcoming.update(0.05, 0., map_data(ahead / 3.6, 300.))
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken and sign._limit_text == expected and not glow.called

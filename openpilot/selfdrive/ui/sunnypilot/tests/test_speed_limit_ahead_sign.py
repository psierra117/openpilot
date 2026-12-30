import json
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.ui.sunnypilot.mici.onroad import speed_limit_ahead as sign_module
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.speed_limit_ahead import CameraSigns, UpcomingLimit, condition, format_distance



@pytest.fixture(autouse=True)
def no_window(mocker):
  """Drawing crashes without one"""
  for name in ("draw_triangle_fan", "draw_texture_ex", "draw_line_ex"):
    mocker.patch.object(sign_module.rl, name)
  mocker.patch.object(sign_module.gui_app, "texture", return_value=SimpleNamespace(width=34, height=24))


@pytest.mark.parametrize("meters,metric,imperial", [(3, "10 m", "50 ft"), (84, "80 m", "300 ft"), (290, "300 m", "950 ft"),
                                                    (480, "500 m", "0.3 mi"), (1240, "1.2 km", "0.8 mi")])
def test_format_distance(meters, metric, imperial):
  assert format_distance(meters, True) == metric and format_distance(meters, False) == imperial


def plan_message(limit, offer_id):
  return SimpleNamespace(speedLimit=SimpleNamespace(resolver=SimpleNamespace(speedLimitLast=limit, source=2),
                                                    assist=SimpleNamespace(state=0, pace=0, early=0, earlyLimit=0.),
                                                    camera=SimpleNamespace(offerId=offer_id)))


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
  plan = plan_message(limit, 0)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=toggle, sm={
    "selfdriveState": SimpleNamespace(alertType="speedLimitPreActive/warning" if asking else ""),
    "longitudinalPlanSP": plan}))
  sign = sign_module.SpeedLimitAheadSign()
  sign._upcoming.update(0.05, 0., map_data(14., 300.))
  draw_text = mocker.Mock()
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), asking, draw_text)
  assert not sign._broken
  assert sign_module.rl.draw_circle_v.called == (expected is not None)
  if expected is not None:
    assert (sign._limit_text, sign._distance_text) == expected and draw_text.called == bool(expected[1])


def camera_sign(sign_id, limit, **extra):
  return {"id": sign_id, "kind": "limit", "limit": limit, "other_lane": False, "distance": 0, "length": 0, "second": False,
          "time": False, "wet": False, "uncertain": False} | extra


def test_camera_signs_one_after_the_other():
  signs = CameraSigns()
  assert signs.current(100.) is None
  raw = json.dumps({"signs": [camera_sign(100_000, 100), camera_sign(100_001, 80, time=True, second=True), camera_sign(100_002, 40, other_lane=True)]}).encode()
  signs.receive(raw, 100.)
  assert signs.current(100.)["limit"] == 100 and signs.current(103.9)["limit"] == 100
  signs.receive(raw, 104.)  # still in the message
  assert signs.current(104.1)["limit"] == 80 and condition(signs.current(104.1)) == "time"
  assert signs.current(112.)["limit"] == 80 and signs.current(112.2)["limit"] == 100  # the second one is only shown for a while
  signs.drive(799., 0., "")
  assert signs.current(113.)["limit"] == 100
  signs.drive(2., 0., "")
  assert signs.current(113.) is None
  assert set(signs.signs) == {100_000, 100_001, 100_002}


@pytest.mark.parametrize("extra,asking,expected", [
  ({"time": True}, False, ("80", "", "time")), ({"wet": True}, True, ("80", "", "wet")), ({"uncertain": True}, False, ("80", "", "uncertain")),
  ({"distance": 200}, False, ("80", "200 m", "")), ({}, True, ("80", "", "")),
])
def test_draws_the_condition(mocker, extra, asking, expected):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex", "draw_line_ex", "draw_triangle_fan"):
    mocker.patch.object(sign_module.rl, name)
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
  plan = plan_message(80 / 3.6, 99_000)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, sm={
    "selfdriveState": SimpleNamespace(alertType="speedLimitPreActive/warning" if asking else ""), "longitudinalPlanSP": plan}))
  sign = sign_module.SpeedLimitAheadSign()
  sign._camera.receive(json.dumps({"signs": [camera_sign(99_000, 80, **extra)]}).encode(), 100.)
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken and (sign._limit_text, sign._distance_text, sign._condition) == expected


@pytest.mark.parametrize("picture_age,tsr,sla,hidden,sign_shown,expected", [
  (0.2, 1, 3, False, False, "white"), (0.2, 2, 3, False, False, "green"),
  (0.2, 2, 1, False, False, "white"),  # Speed Limit Assist isn't on, nothing is offered
  (3., 2, 3, False, False, None),  # no pictures
  (0.2, 2, 3, True, False, None),  # the set speed is there
  (0.2, 2, 3, False, True, None),  # a sign is there
])
def test_the_eye(mocker, picture_age, tsr, sla, hidden, sign_shown, expected):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module.gui_app, "texture", return_value=SimpleNamespace(width=48, height=34))
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex"):
    mocker.patch.object(sign_module.rl, name)
  draw = mocker.patch.object(sign_module.rl, "draw_texture_ex")
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, tsr_mode=tsr, speed_limit_mode=sla,
                                                               sm={"selfdriveState": SimpleNamespace(alertType="")}))
  sign = sign_module.SpeedLimitAheadSign()
  sign._last_picture = 100. - picture_age
  mocker.patch.object(sign, "_draw_source")  # another eye
  if sign_shown:
    sign._camera.receive(json.dumps({"signs": [camera_sign(99_000, 80)]}).encode(), 100.)
  for _ in range(60):
    draw.reset_mock()
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), hidden, mocker.Mock())
  assert not sign._broken and draw.called == (expected is not None)
  if expected:
    color = draw.call_args.args[-1]
    assert (color.r == 255) == (expected == "white")


def taken_messages(state, limit, event="", source=2):
  return {"selfdriveState": SimpleNamespace(alertType=event), "longitudinalPlanSP": SimpleNamespace(speedLimit=SimpleNamespace(
    resolver=SimpleNamespace(speedLimitLast=limit, source=source), assist=SimpleNamespace(state=state, pace=0, early=0, earlyLimit=0.),
    camera=SimpleNamespace(offerId=0)))}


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


@pytest.mark.parametrize("limit,road,extra,meters", [(120, "A 1", {}, 700.), (70, "B 1", {}, 800.), (70, "Side road", {}, 800.), (50, "", {}, 300.),
                                                    (80, "", {"length": 500}, 580.), (80, "", {"length": 3000}, 800.)])
def test_how_long_a_camera_sign_stays(limit, road, extra, meters):
  assert sign_module.hold_m(camera_sign(1, limit, **extra), road) == pytest.approx(meters)


@pytest.mark.parametrize("what,stays", [("end", False), ("other end", True), ("new", False), ("implausible", True), ("turn", False), ("bend", True)])
def test_what_ends_a_camera_sign(what, stays):
  signs = CameraSigns()
  signs.drive(0., 0., "B 1")
  signs.receive(json.dumps({"signs": [camera_sign(100_000, 70)]}).encode(), 100.)
  assert signs.current(100.)["limit"] == 70
  new = {"end": {"kind": "end"}, "other end": {"kind": "end", "other_lane": True}, "new": {}, "implausible": {"implausible": True}}.get(what)
  if new is not None:
    signs.receive(json.dumps({"signs": [camera_sign(110_000, 0 if "kind" in new else 100, **new)]}).encode(), 110.)
  else:
    signs.drive(100., 0.01, "Side road" if what == "turn" else "B 1")
  shown = signs.current(111.)
  assert (shown is not None and shown["limit"] == 70) == stays


@pytest.mark.parametrize("camera,offer,expected", [(False, 0, "map"), (True, 0, "eye"), (True, 99_000, "eye")])
def test_where_the_limit_comes_from(mocker, camera, offer, expected):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex"):
    mocker.patch.object(sign_module.rl, name)
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
  sm = taken_messages(sign_module.State.preActive if offer else sign_module.State.inactive, 20., "speedLimitPreActive/warning" if offer else "")
  sm["longitudinalPlanSP"].speedLimit.camera.offerId = offer
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=True, sm=sm, tsr_mode=2, speed_limit_mode=3))
  sign, draw_text = sign_module.SpeedLimitAheadSign(), mocker.Mock()
  source = mocker.patch.object(sign, "_draw_source")
  sign._upcoming.update(0.05, 0., map_data(100 / 3.6, 300.))
  if camera:
    sign._camera.receive(json.dumps({"signs": [camera_sign(99_000, 70)]}).encode(), 100.)
  for _ in range(30):
    source.reset_mock()
    draw_text.reset_mock()
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, draw_text)
  assert not sign._broken
  drawn = ["eye" if call.args[1] else "map" for call in source.call_args_list]
  assert drawn == ([expected] if offer or not camera else ["eye", "map"])  # the map's next limit is beside the camera's
  assert draw_text.called == (not offer)


@pytest.mark.parametrize("early,pace,color,res", [("available", "none", None, True), ("accepted", "slowing", "YELLOW_GLOW", False),
                                                  ("accepted", "tooFast", "RED_GLOW", False), ("accepted", "reached", "GREEN_GLOW", False),
                                                  ("none", "none", None, None)])
def test_the_next_limit_can_be_taken_early(mocker, early, pace, color, res):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex", "draw_rectangle_rounded", "draw_rectangle_rounded_lines_ex"):
    mocker.patch.object(sign_module.rl, name)
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
  glow = mocker.patch.object(sign_module, "draw_glow")
  sm = taken_messages(sign_module.State.active, 100 / 3.6)
  assist = sm["longitudinalPlanSP"].speedLimit.assist
  assist.early, assist.pace, assist.earlyLimit = getattr(sign_module.EarlyState, early), getattr(sign_module.Pace, pace), 70 / 3.6
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, sm=sm))
  sign = sign_module.SpeedLimitAheadSign()
  sign._upcoming.update(0.05, 0., map_data(70 / 3.6, 600.))
  sign._taken.update(sm, 100.)
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken and (sign._limit_text == "70") == (early != "none")
  assert (glow.call_args.args[3] if glow.called else None) == (getattr(sign_module, color) if color else None)
  assert any(c.args[1] == "RES" for c in sign_module.rl.draw_text_ex.call_args_list) == bool(res)


def test_yellow_until_slow_enough():
  taken, State, Pace = sign_module.TakenLimit(), sign_module.State, sign_module.Pace
  sm = taken_messages(State.active, 20.)
  sm["longitudinalPlanSP"].speedLimit.assist.pace = Pace.slowing
  taken.update(sm, 100.)
  taken.update(sm, 130.)
  sm["longitudinalPlanSP"].speedLimit.assist.pace = Pace.reached
  taken.update(sm, 130.1)
  assert taken.new(134.) and not taken.new(136.) and sign_module.glow_color(taken.pace) == sign_module.GREEN_GLOW

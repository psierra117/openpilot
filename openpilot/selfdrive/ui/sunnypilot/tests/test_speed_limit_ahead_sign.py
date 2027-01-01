import json
from itertools import pairwise
from types import SimpleNamespace

import pytest

from openpilot.cereal import messaging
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
  return SimpleNamespace(speedLimit=SimpleNamespace(resolver=SimpleNamespace(speedLimitLast=limit, speedLimit=limit, source=2),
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
  plan = plan_message(limit, 0)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=toggle, tsr_mode=2, speed_limit_mode=3, sm={
    "selfdriveState": SimpleNamespace(alertType="speedLimitPreActive/warning" if asking else ""),
    "longitudinalPlanSP": plan}))
  sign = sign_module.SpeedLimitAheadSign()
  sign._upcoming.update(0.05, 0., map_data(14., 300.))
  draw_text = mocker.Mock()
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), asking, draw_text)
  assert not sign._broken
  assert sign_module.rl.draw_circle_v.called == (expected is not None)  # ty: ignore[missing-attribute]
  if expected is not None:
    assert (sign._limit_text, sign._distance_text) == expected and draw_text.called == bool(expected[1])


def camera_sign(sign_id, limit, **extra):
  return {"id": sign_id, "kind": "limit", "limit": limit, "other_lane": False, "distance": 0, "length": 0, "second": False,
          "time": False, "wet": False, "uncertain": False} | extra


def limit_at(signs, now):
  sign = signs.current(now)
  assert sign is not None
  return sign["limit"]


def test_camera_signs_one_after_the_other():
  signs = CameraSigns()
  assert signs.current(100.) is None
  raw = json.dumps({"signs": [camera_sign(100_000, 100), camera_sign(100_001, 80, time=True, second=True), camera_sign(100_002, 40, other_lane=True)]}).encode()
  signs.receive(raw, 100.)
  assert limit_at(signs, 100.) == 100 and limit_at(signs, 103.9) == 100
  signs.receive(raw, 104.)  # still in the message
  assert limit_at(signs, 104.1) == 80 and condition(signs.current(104.1) or {}) == "time"
  assert limit_at(signs, 112.) == 80 and limit_at(signs, 112.2) == 100  # the second one is only shown for a while
  signs.drive(799., 0., "")
  assert limit_at(signs, 113.) == 100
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
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, tsr_mode=2, speed_limit_mode=3, sm={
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
  (0.2, 2, 3, False, True, "green"),  # below a sign
  (3., 2, 3, False, True, None),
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
    position, color = draw.call_args.args[1], draw.call_args.args[-1]
    assert (position.y > sign_module.MARGIN + 2 * sign_module.RADIUS) == sign_shown and draw.call_count == 1
    assert (color.r == 255) == (expected == "white")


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
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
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


@pytest.mark.parametrize("limit,road,extra,meters", [(120, "A 1", {}, 1200.), (70, "B 1", {}, 800.), (70, "Side road", {}, 800.), (50, "", {}, 300.),
                                                    (80, "", {"length": 500}, 580.), (80, "", {"length": 3000}, 800.)])
def test_how_long_a_camera_sign_stays(limit, road, extra, meters):
  assert sign_module.hold_m(camera_sign(1, limit, **extra), road) == pytest.approx(meters)


@pytest.mark.parametrize("what,stays", [("end", False), ("other end", True), ("new", False), ("implausible", True), ("turn", False), ("bend", True)])
def test_what_ends_a_camera_sign(what, stays):
  signs = CameraSigns()
  signs.drive(0., 0., "B 1")
  signs.receive(json.dumps({"signs": [camera_sign(100_000, 70)]}).encode(), 100.)
  assert limit_at(signs, 100.) == 70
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
                                                  ("accepted", "tooFast", "RED_GLOW", False), ("accepted", "speedingUp", "BLUE_GLOW", False),
                                                  ("accepted", "reached", "GREEN_GLOW", False),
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


@pytest.mark.parametrize("state,read,ahead,expected", [
  ("active", 70, 0, [("100", True, True), ("70", True, False)]),  # beside the limit in use, that one is from the camera as well (source)
  ("active", 70, 50, [("100", True, True), ("70", True, False), ("50", False, False)]),  # and the map's next limit
  ("active", 70, 70, [("100", True, True), ("70", False, False)]),  # the camera read the map's next one
  ("active", 100, 0, [("100", True, True)]),
  ("inactive", 70, 0, [("70", True, False)]),  # the driver chose another speed
])
@pytest.mark.parametrize("tsr", [1, 2])
def test_another_limit_from_the_camera(mocker, tsr, state, read, ahead, expected):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex"):
    mocker.patch.object(sign_module.rl, name)
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
  sm = taken_messages(getattr(sign_module.State, state), 100 / 3.6, source=sign_module.Source.car)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=True, sm=sm, tsr_mode=tsr, speed_limit_mode=3))
  sign = sign_module.SpeedLimitAheadSign()
  sign._taken.update(sm)
  sign._camera.receive(json.dumps({"signs": [camera_sign(99_000, read)]}).encode(), 100.)
  if ahead:
    sign._upcoming.update(0.05, 0., map_data(ahead / 3.6, 300.))
  draw = mocker.patch.object(sign, "_draw_sign")
  for _ in range(30):
    draw.reset_mock()
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken
  assert [(c.args[1], c.args[3], c.args[4] > 0.5) for c in draw.call_args_list] == expected
  x = [c.args[0].x for c in draw.call_args_list]
  assert all(b - a == pytest.approx(2 * sign_module.RADIUS + sign_module.NEXT_GAP) for a, b in pairwise(x))


@pytest.mark.parametrize("roadworks,camera,picture_age,expected", [(True, True, 0., True), (False, True, 0., False), (True, False, 0., False),
                                                                   (True, True, 3., False)])
def test_roadworks_at_the_cameras_limit(mocker, roadworks, camera, picture_age, expected):
  mocker.patch.object(sign_module.gui_app, "font", return_value=None)
  mocker.patch.object(sign_module, "measure_text_cached", return_value=SimpleNamespace(x=10, y=10))
  for name in ("draw_circle_v", "draw_text_ex"):
    mocker.patch.object(sign_module.rl, name)
  mocker.patch.object(sign_module.time, "monotonic", return_value=100.)
  sm = taken_messages(sign_module.State.active, 80 / 3.6, source=sign_module.Source.car if camera else sign_module.Source.map)
  mocker.patch.object(sign_module, "ui_state", SimpleNamespace(is_metric=True, show_next_speed_limit=False, sm=sm, tsr_mode=2, speed_limit_mode=3))
  sign = sign_module.SpeedLimitAheadSign()
  sign._taken.update(sm)
  sign._last_picture = 100. - picture_age
  sign._camera.receive(json.dumps({"roadworks": roadworks, "signs": []}).encode(), 100.)
  draw = mocker.patch.object(sign, "_draw_roadworks", wraps=sign._draw_roadworks)
  for _ in range(30):
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), False, mocker.Mock())
  assert not sign._broken and draw.called == expected

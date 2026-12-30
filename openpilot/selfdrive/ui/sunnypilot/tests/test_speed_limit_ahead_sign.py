import json
from types import SimpleNamespace

import pytest

from openpilot.selfdrive.ui.sunnypilot.mici.onroad import speed_limit_ahead as sign_module
from openpilot.selfdrive.ui.sunnypilot.mici.onroad.speed_limit_ahead import CameraSigns, UpcomingLimit, condition, format_distance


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
  plan = SimpleNamespace(speedLimit=SimpleNamespace(resolver=SimpleNamespace(speedLimitLast=limit), camera=SimpleNamespace(offerId=0)))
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
  return {"id": sign_id, "kind": "limit", "limit": limit, "other_lane": False, "distance": 0, "time": False, "wet": False, "uncertain": False} | extra


def test_camera_signs_one_after_the_other():
  signs = CameraSigns()
  assert signs.current(100.) is None
  raw = json.dumps({"signs": [camera_sign(100_000, 100), camera_sign(100_001, 80, time=True), camera_sign(100_002, 40, other_lane=True)]}).encode()
  signs.receive(raw, 100.)
  assert signs.current(100.)["limit"] == 100 and signs.current(103.9)["limit"] == 100
  signs.receive(raw, 104.)  # still in the message
  assert signs.current(104.1)["limit"] == 80 and condition(signs.current(104.1)) == "time"
  assert signs.current(112.)["limit"] == 80 and signs.current(112.2) is None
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
  plan = SimpleNamespace(speedLimit=SimpleNamespace(resolver=SimpleNamespace(speedLimitLast=80 / 3.6), camera=SimpleNamespace(offerId=99_000)))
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
  if sign_shown:
    sign._camera.receive(json.dumps({"signs": [camera_sign(99_000, 80)]}).encode(), 100.)
  for _ in range(60):
    draw.reset_mock()
    sign.render(sign_module.rl.Rectangle(60, 0, 476, 240), hidden, mocker.Mock())
  assert not sign._broken and draw.called == (expected is not None)
  if expected:
    color = draw.call_args.args[-1]
    assert (color.r == 255) == (expected == "white")

"""The driver, the set speed (card's code), the resolver and Speed Limit Assist together, frame by frame"""
import json
import random
from types import SimpleNamespace

import pytest

from opendbc.car import structs
from opendbc.car.structs import car
from openpilot.cereal import custom, messaging
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.car.cruise_ext import VCruiseHelperSP
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit import speed_limit_assist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.camera_limit import CameraLimit
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode as SpeedLimitMode, Policy
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP
from openpilot.sunnypilot.tsr import PARAM, SERVICE, Mode

State = custom.LongitudinalPlanSP.SpeedLimit.AssistState
Button = car.CarState.ButtonEvent.Type


def selfdrive_state(personality):
  """A real message: its enums aren't integers"""
  msg = messaging.new_message("selfdriveState")
  msg.selfdriveState.personality = personality
  return msg.as_reader().selfdriveState


class FakeSubMaster(dict):
  def __init__(self):
    super().__init__({
      "carStateSP": SimpleNamespace(speedLimit=0.), "carState": SimpleNamespace(vCruiseCluster=0.),
      "liveMapDataSP": SimpleNamespace(speedLimit=0., speedLimitValid=False, speedLimitAhead=0., speedLimitAheadValid=False,
                                       speedLimitAheadDistance=0., roadName=""),
      "selfdriveState": selfdrive_state("standard"), "gpsLocation": SimpleNamespace(unixTimestampMillis=1e15), SERVICE: b"{}"})
    self.logMonoTime = {SERVICE: 0, "liveMapDataSP": 0}
    self.seen = {SERVICE: False}


@pytest.fixture(autouse=True)
def clock(mocker):
  """The simulation's time instead of the real one"""
  now = SimpleNamespace(t=100.)
  mocker.patch.object(speed_limit_assist.time, "monotonic", lambda: now.t)
  Drive.clock = now
  return now


class Drive:
  clock: SimpleNamespace

  def __init__(self, map_limit=100, set_speed=None, policy=Policy.combined, mode=Mode.assist, sla_mode=SpeedLimitMode.assist, pcm=False, speed=None):
    params = Params()
    params.put(PARAM, int(mode), block=True)
    params.put("SpeedLimitMode", int(sla_mode), block=True)
    params.put("SpeedLimitPolicy", int(policy), block=True)
    params.put_bool("SpeedLimitAssistPredictive", True, block=True)
    params.put_bool("IsMetric", True, block=True)
    CP = car.CarParams.new_message(brand="volkswagen", openpilotLongitudinalControl=True, pcmCruise=pcm)
    CP_SP = custom.CarParamsSP.new_message(pcmCruiseSpeed=True)
    self.sla, self.resolver = SpeedLimitAssist(CP, CP_SP), SpeedLimitResolver()
    self.camera = CameraLimit(params, supported=not self.sla.pcm_op_long)
    self.card = VCruiseHelperSP(structs.CarParams(openpilotLongitudinalControl=True), structs.CarParamsSP(pcmCruiseSpeed=True))
    self.card.v_cruise_min = 8
    self.sm = FakeSubMaster()
    self.set_speed = float(set_speed or map_limit)
    self.speed = speed
    self.toggle, self.frame, self.next_id = 0, 0, 1
    self.enabled = True
    self.signs: list = []
    self.states: list = []
    self.set_speeds: list = []
    self.map(map_limit)
    self.run(3.)

  def map(self, limit, road="A 1"):
    data = self.sm["liveMapDataSP"]
    data.speedLimit, data.speedLimitValid, data.roadName = limit * CV.KPH_TO_MS, limit > 0, road

  def sign(self, limit, kind="limit", **extra):
    data = {"id": self.next_id, "kind": kind, "limit": limit, "agreement": 1., "second": False, "length": 0, "distance": 0, "left": False,
            "both_sides": False, "other_lane": False, "overhead": False} | extra
    self.next_id += 1
    self.signs = [*self.signs, data][-5:]
    return data["id"]

  def press(self, button):
    """released: confirms what's asked, otherwise changes the set speed by 10"""
    if not self.card.update_speed_limit_assist_pre_active_confirmed(button):
      self.set_speed += 10 if button == Button.accelCruise else -10
    self.toggle ^= 1 << button

  def step(self):
    self.clock.t += DT_MDL
    if self.frame % 4 == 0:  # 5 Hz
      self.sm[SERVICE] = json.dumps({"signs": self.signs}).encode()
      self.sm.logMonoTime[SERVICE], self.sm.seen[SERVICE] = self.frame + 1, True
    if self.frame % 20 == 0:
      self.sm.logMonoTime["liveMapDataSP"] = self.frame + 1
    v_ego = (self.speed or self.set_speed) * CV.KPH_TO_MS
    self.sm["carState"].vCruiseCluster = self.set_speed
    self.sla.update_buttons(self.toggle)
    # as in LongitudinalPlannerSP.update_targets
    self.resolver.update(v_ego, self.sm, self.camera, self.sla)
    if self.camera:
      self.camera.hand_over(self.resolver, self.sla)
    has_limit = self.resolver.speed_limit_valid or self.resolver.speed_limit_last_valid
    self.sla.update(self.enabled, False, v_ego, 0., self.set_speed * CV.KPH_TO_MS, self.resolver.speed_limit, self.resolver.speed_limit_final_last,
                    has_limit, self.resolver.distance, EventsSP(), self.camera.force_confirm if self.camera else False)
    # card
    plan = custom.LongitudinalPlanSP.new_message()
    plan.speedLimit.resolver = {"speedLimitValid": self.resolver.speed_limit_valid, "speedLimitLastValid": self.resolver.speed_limit_last_valid,
                                "speedLimitFinalLast": float(self.resolver.speed_limit_final_last)}
    plan.speedLimit.assist.state = self.sla.state
    self.card.v_cruise_kph = self.card.v_cruise_cluster_kph = self.set_speed
    self.card.update_speed_limit_assist(True, plan)
    if self.enabled:
      self.card.update_speed_limit_assist_v_cruise_non_pcm()
      self.set_speed = float(self.card.v_cruise_kph)
    plan.speedLimit.camera.reactions = [{"id": i, "reaction": r} for i, r in (self.camera.reactions if self.camera else ())]
    self.states.append(self.sla.state)
    self.set_speeds.append(self.set_speed)
    self.frame += 1

  def run(self, seconds):
    self.states, self.set_speeds = [], []
    for _ in range(round(seconds / DT_MDL)):
      self.step()
    assert not (self.camera and self.camera.broken)

  @property
  def asks(self):
    return self.sla.state == State.preActive

  @property
  def asked_for(self):
    return round(self.resolver.speed_limit * CV.MS_TO_KPH) if self.asks else None

  def reaction(self, sign_id):
    return [r for i, r in self.camera.reactions if i == sign_id]


@pytest.mark.parametrize("map_limit,limit", [(100, 80), (120, 100), (100, 70), (50, 30)])
def test_asks_and_waits_for_the_driver(map_limit, limit):
  d = Drive(map_limit)
  assert d.sla.state == State.active
  sign = d.sign(limit)
  d.run(2.)
  assert d.asked_for == limit and d.set_speed == map_limit
  d.press(Button.decelCruise)
  d.run(2.)
  assert d.set_speed == limit and d.sla.state == State.active and d.reaction(sign) == ["accepted"]


@pytest.mark.parametrize("map_limit,limit", [(100, 80), (50, 30)])
def test_no_reaction_changes_nothing(map_limit, limit):
  d = Drive(map_limit)
  sign = d.sign(limit)
  d.run(20.)
  assert set(d.set_speeds) == {map_limit} and d.reaction(sign) == ["expired"]
  assert d.sla.state == State.active and round(d.resolver.speed_limit * 3.6) == map_limit
  asked = [i for i, s in enumerate(d.states) if s == State.preActive]
  assert len(asked) == pytest.approx(5. / DT_MDL, abs=3) and asked[-1] - asked[0] == len(asked) - 1  # once
  d.map(map_limit + 20)  # and the map goes on as before
  d.run(1.)
  assert d.set_speed == 120 if map_limit == 100 else d.asked_for == 70


def test_the_other_button_declines_at_once():
  d = Drive(100)
  sign = d.sign(80)
  d.run(2.)
  assert d.asks
  d.press(Button.accelCruise)
  d.run(0.3)
  assert not d.asks and d.set_speed == 110 and d.reaction(sign) == ["rejected"]
  d.run(10.)
  assert set(d.set_speeds) == {110}
  d.sign(80)  # the same one again, on the next mast
  d.run(5.)
  assert not d.asks and State.preActive not in d.states


def test_a_button_pressed_before_the_question_isnt_an_answer():
  d = Drive(100, set_speed=100)
  d.sign(80)
  while d.camera.offer is None:
    d.toggle ^= 1 << Button.decelCruise  # released in every frame, without changing the set speed
    d.step()
  d.run(1.)
  assert d.asked_for == 80 and d.set_speed == 100


def test_own_set_speed_stays_after_declining():
  d = Drive(50, set_speed=60)
  d.run(10.)
  assert d.sla.state == State.inactive and d.set_speed == 60
  d.sign(30)
  d.run(20.)
  assert set(d.set_speeds) == {60} and d.sla.state == State.inactive
  assert d.states.count(State.preActive) < 5.2 / DT_MDL  # the map's 50 isn't asked again


@pytest.mark.parametrize("ends", ["end sign", "map", "road", "length", "map unknown"])
def test_never_faster_without_the_driver(ends):
  d = Drive(120)
  d.sign(80, length=400 if ends == "length" else 0)
  d.run(2.)
  d.press(Button.decelCruise)
  d.run(10.)  # 220 m
  assert d.set_speed == 80 and d.sla.state == State.active
  if ends == "end sign":
    d.sign(0, "end")
  elif ends == "map":
    d.map(100)
  elif ends == "road":
    d.map(120, "A 2")
  elif ends == "map unknown":
    d.map(0)
    d.run(5.)
    d.sign(0, "end")
    d.run(5.)
    assert set(d.set_speeds) == {80} and State.preActive not in d.states
    d.map(120)
  d.run(4. if ends != "length" else 11.)
  assert d.asked_for == (100 if ends == "map" else 120) and set(d.set_speeds) == {80}
  d.run(10.)
  assert set(d.set_speeds) == {80} and not d.asks
  d.map(130, "A 3")  # it still asks when the next limit comes
  d.run(2.)
  assert d.asks and d.set_speed == 80


def test_map_takes_over_the_same_limit():
  d = Drive(100)
  d.sign(80)
  d.run(2.)
  d.press(Button.decelCruise)
  d.run(3.)
  d.map(80)
  d.run(3.)
  assert set(d.states) == {State.active} and d.camera.accepted is None and d.set_speed == 80
  d.map(100)  # now a map limit like any other
  d.run(2.)
  assert d.set_speed == 100


def test_map_says_the_same():
  d = Drive(80)
  sign = d.sign(80)
  d.run(5.)
  assert set(d.states) == {State.active} and d.reaction(sign) == ["map_agrees"]
  # the map notices the sign a moment later, while the driver is asked: a map limit, changes by itself from 70 on
  d = Drive(100)
  sign = d.sign(80)
  d.run(2.)
  assert d.asks
  d.map(80)
  d.run(1.)
  assert d.set_speed == 80 and d.sla.state == State.active and d.reaction(sign) == ["map_agrees"]
  # or knows that it comes next
  d = Drive(100)
  data = d.sm["liveMapDataSP"]
  data.speedLimitAhead, data.speedLimitAheadValid, data.speedLimitAheadDistance = 80 / 3.6, True, 40.
  sign = d.sign(80)
  d.run(0.5)
  assert d.reaction(sign) == ["map_agrees"]


def test_map_drops_while_asking():
  d = Drive(120)
  sign = d.sign(100)
  d.run(2.)
  assert d.asked_for == 100
  d.map(80)
  d.run(1.)
  assert d.set_speed == 80 and d.reaction(sign) == ["shown"]


def test_higher_than_the_map():
  for policy, asked in ((Policy.combined, None), (Policy.map_data_priority, None), (Policy.car_state_priority, 100)):
    d = Drive(80, policy=policy)
    sign = d.sign(100)
    d.run(2.)
    assert d.asked_for == asked and d.set_speed == 80
    assert d.reaction(sign) == ([] if asked else ["shown"])


def test_map_data_priority_only_uses_the_camera_without_a_map_limit():
  d = Drive(0, set_speed=100, policy=Policy.map_data_priority)
  d.sign(80)
  d.run(2.)
  assert d.asked_for == 80


def test_two_limits_one_after_the_other():
  d = Drive(120)
  d.sign(100)
  second = d.sign(80, second=True)
  d.run(2.)
  assert d.asked_for == 100
  d.press(Button.decelCruise)
  d.run(1.5)
  assert not d.asks and d.set_speed == 100
  d.run(2.)
  assert d.asked_for == 80
  d.run(10.)
  assert d.set_speed == 100 and d.reaction(second) == ["expired"] and round(d.resolver.speed_limit * 3.6) == 100


def test_second_limit_when_the_map_knows_the_first():
  d = Drive(100)
  d.sign(100)
  d.sign(80, second=True)
  d.run(3.)
  assert d.asked_for == 80


def test_next_sign_replaces_the_limit():
  d = Drive(120)
  d.sign(80)
  d.run(2.)
  d.press(Button.decelCruise)
  d.run(5.)
  d.sign(60)
  d.run(2.)
  assert d.asked_for == 60
  d.press(Button.decelCruise)
  d.run(5.)
  assert d.set_speed == 60
  d.sign(100, agreement=0.8)  # not sure enough for a higher one
  d.run(3.)
  assert not d.asks
  d.sign(100)
  d.run(3.)
  assert d.asked_for == 100 and d.set_speed == 60


def test_sign_for_the_exit():
  d = Drive(120)
  sign = d.sign(40)
  d.run(20.)
  assert State.preActive not in d.states and d.reaction(sign) == ["shown"]
  d = Drive(120)
  d.sign(40)
  d.run(1.)
  d.speed = 55
  d.run(2.)
  assert d.asked_for == 40


def test_limit_that_starts_further_ahead():
  d = Drive(100)
  d.sign(70, distance=400)
  d.run(13.)
  assert State.preActive not in d.states
  d.run(4.)
  assert d.asked_for == 70
  d = Drive(100)
  sign = d.sign(70, distance=-1)
  d.run(5.)
  assert State.preActive not in d.states and d.reaction(sign) == ["shown"]


def test_disengaged():
  d = Drive(100)
  d.enabled = False
  d.run(2.)
  d.sign(80)
  d.run(3.)
  assert not d.asks
  d.enabled = True
  d.run(2.)
  assert d.asked_for == 80
  d.enabled = False  # brake
  d.run(2.)
  assert d.camera.offer is None and round(d.resolver.speed_limit * 3.6) == 100
  d.enabled = True
  d.run(2.)
  assert d.asked_for == 80
  d.press(Button.decelCruise)
  d.run(2.)
  assert d.set_speed == 80


def test_overridden():
  d = Drive(100)
  sign = d.sign(80)
  d.run(2.)
  d.press(Button.decelCruise)
  d.run(4.)
  d.press(Button.accelCruise)
  d.run(2.)
  assert d.set_speed == 90 and d.reaction(sign) == ["accepted", "overridden"]


@pytest.mark.parametrize("kwargs", [{"mode": Mode.off}, {"mode": Mode.show_only}, {"sla_mode": SpeedLimitMode.information}, {"pcm": True}])
def test_nothing_is_offered(kwargs):
  d = Drive(100, **kwargs)
  sign = d.sign(80)
  d.run(5.)
  assert d.camera.limit == 0. and round(d.resolver.speed_limit * 3.6) == 100 and d.reaction(sign) == ["shown"]
  assert set(d.set_speeds) == {100}


def test_switched_off_while_asking():
  d = Drive(100)
  d.sign(80)
  d.run(1.)
  assert d.asks
  Params().put(PARAM, int(Mode.show_only), block=True)
  d.run(4.)
  assert d.set_speed == 100 and d.sla.state == State.active


@pytest.mark.parametrize("confirmed", [False, True])
def test_an_error_turns_only_the_camera_off(confirmed):
  d = Drive(100)
  d.sign(80)
  d.run(2.)
  if confirmed:
    d.press(Button.decelCruise)
    d.run(3.)
  d.sm[SERVICE] = b"not json"
  d.sm.logMonoTime[SERVICE] = 10**6
  d.resolver.update(100 / 3.6, d.sm, d.camera, d.sla)
  assert d.camera.broken and d.camera.limit == 0. and round(d.resolver.speed_limit * 3.6) == 100
  assert d.sla.state == State.active and d.camera.force_confirm == confirmed

  # the map goes on as without the camera
  d.camera.broken = True
  for limit in (100, 80, 120):
    d.map(limit)
    for _ in range(200):
      d.step()
    if d.asks:
      assert confirmed and limit == 100  # only the first one after the camera's limit
      d.press(Button.accelCruise)
      for _ in range(40):
        d.step()
    assert d.set_speed == limit
  assert not d.camera.force_confirm


def test_the_limit_in_use_during_an_offer():
  d = Drive(100)
  assert d.camera.limit_before_offer is None
  d.sign(80)
  d.run(2.)
  assert d.asks and round(d.camera.limit_before_offer * 3.6) == 100 and round(d.resolver.speed_limit_last * 3.6) == 80
  d.run(6.)
  assert d.camera.limit_before_offer is None and round(d.resolver.speed_limit_last * 3.6) == 100


def test_stops_without_messages():
  d = Drive(100, set_speed=100)
  d.enabled = False
  d.run(1.)
  sign = d.sign(80)
  d.run(1.)
  for _ in range(60):
    d.camera.update(d.sm, d.resolver, d.sla)
  assert d.reaction(sign) == ["shown"] and not d.camera.pending


def random_drive(d, rng, map_limit, seconds, signs=True, presses=True, other_limits=()):
  """Every second something can happen. Returns the frames of the driver's button presses"""
  pressed, start = [], d.frame
  for _ in range(seconds):
    event = rng.random()
    if signs and event < 0.15:
      d.sign(rng.choice([30, 50, 60, 70, 80, 100, 120]), agreement=rng.choice([0.8, 1.]), second=rng.random() < 0.2, length=rng.choice([0, 0, 200]),
             distance=rng.choice([0, 0, 0, 150, -1]), left=rng.random() < 0.2, other_lane=rng.random() < 0.1)
    elif signs and event < 0.2:
      d.sign(0, "end")
    elif event < 0.25:
      d.map(rng.choice([map_limit, 0, *other_limits]), rng.choice(["A 1", "A 2"]))
    elif presses and event < 0.4:
      button = rng.choice([Button.accelCruise, Button.decelCruise])
      if not 40 < d.set_speed < 130:
        button = Button.decelCruise if d.set_speed > 40 else Button.accelCruise
      d.press(button)
      pressed.append(d.frame - start)
    elif event < 0.42:
      d.enabled = not d.enabled
    speeds, states = d.set_speeds, d.states
    d.run(1.)
    d.set_speeds, d.states = speeds + d.set_speeds, states + d.states
  return pressed


@pytest.mark.parametrize("seed", range(40))
def test_the_camera_never_changes_the_speed_without_a_button(seed):
  """The map's limit stays the same, so every change has to be the driver's"""
  rng = random.Random(seed)
  map_limit = rng.choice([50, 70, 100, 120])
  d = Drive(map_limit, policy=rng.choice([Policy.combined, Policy.map_data_priority, Policy.car_state_priority, Policy.car_state_only]))
  d.run(1.)
  before = len(d.set_speeds)
  pressed = [before + p for p in random_drive(d, rng, map_limit, 300)]
  changes = [i for i in range(1, len(d.set_speeds)) if d.set_speeds[i] != d.set_speeds[i - 1]]
  assert len(d.camera.reactions) == 8 and changes
  assert not [(i, d.set_speeds[i - 1], d.set_speeds[i]) for i in changes if not any(0 <= i - p <= 6 for p in pressed)]


@pytest.mark.parametrize("seed", range(10))
@pytest.mark.parametrize("mode", [Mode.off, Mode.show_only])
def test_without_assist_nothing_is_different(seed, mode):
  drives = []
  for signs in (True, False):
    d = Drive(100, mode=mode)
    if not signs:
      d.camera = None
    rng, actions = random.Random(seed), random.Random(seed + 1000)
    for _ in range(100):
      if signs and rng.random() < 0.3:
        d.sign(rng.choice([30, 60, 80, 120]))
      random_drive(d, actions, 100, 1, signs=False, other_limits=(50, 80, 130))
      drives.append((signs, d.frame, d.set_speed, d.sla.state, d.resolver.speed_limit, tuple(d.set_speeds)))
  half = len(drives) // 2
  assert [x[1:] for x in drives[:half]] == [x[1:] for x in drives[half:]]

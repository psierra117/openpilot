import pytest

from openpilot.cereal import log
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import SpeedLimitAhead, SpeedLimitBrake
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit import CONFIRM_DROP, drop_kph
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver

Personality = log.LongitudinalPersonality


def in_message(personality):
  """As plannerd gets it: an enum that isn't an integer"""
  return log.SelfdriveState.new_message(personality=personality).as_reader().personality
KPH = CV.KPH_TO_MS


class Drive:
  """Constant speed towards a sign, with a map that updates once a second"""
  def __init__(self, kph, current, upcoming, sign=1000., personality=Personality.standard):
    self.ahead, self.v, self.current, self.next = SpeedLimitAhead(), kph * KPH, current, upcoming
    self.to_sign, self.personality, self.frame, self.map = sign, personality, 0, True

  def step(self, seconds=DT_MDL):
    for _ in range(round(seconds / DT_MDL)):
      self.limit, self.distance = self.ahead.update(self.v, self.current * KPH, self.next * KPH, abs(self.to_sign), self.map and self.frame % 20 == 0,
                                                    lambda limit: limit, in_message(self.personality))
      self.to_sign -= self.v * DT_MDL
      self.frame += 1
    return round(self.limit * CV.MS_TO_KPH)

  def until(self, limit):
    while self.step() != limit:
      assert self.to_sign > -500
    return self.to_sign


@pytest.mark.parametrize("personality,low,high", [(Personality.aggressive, 180, 240), (Personality.standard, 280, 340), (Personality.relaxed, 560, 630)])
def test_brakes_earlier_when_relaxed(personality, low, high):
  assert low < Drive(100, 100, 50, personality=personality).until(50) < high


def test_higher_limit_shortly_before_the_sign():
  assert 2.0 < Drive(50, 50, 70, sign=300).until(70) / (50 * KPH) <= 2.5
  assert 1.5 < Drive(50, 50, 60, sign=300).until(60) / (50 * KPH) < 2.1


def test_keeps_the_lower_limit_once_slow_enough():
  d = Drive(100, 100, 50)
  d.until(50)
  d.v = 45 * KPH
  assert all(d.step() == 50 for _ in range(100))


@pytest.mark.parametrize("kph", [8, 20, 50, 100])
def test_holds_through_the_maps_delay_behind_the_sign(kph):
  d = Drive(kph, 100, 50, sign=5)
  d.until(50)
  while d.to_sign > -40:  # the map still reports the old limit, and a growing distance
    assert d.step() == 50
  d.current, d.next = 50, 0
  assert d.step(2) == 50 and d.ahead.limit == 0


@pytest.mark.parametrize("kph", [8, 20, 50, 100])
def test_gives_up_when_the_map_never_switches(kph):
  d = Drive(kph, 100, 50, sign=5)
  d.until(50)
  d.step(110 / d.v + 4)
  assert d.step() == 100  # and doesn't start over for the same sign
  assert d.step(5) == 100


def test_turned_off_before_the_sign():
  d = Drive(100, 100, 50)
  d.until(50)
  d.next = 0
  assert d.step(1) == 50 and d.step(4) == 100


def test_the_map_says_nothing_before_the_sign():
  d = Drive(100, 100, 50)
  d.until(50)
  d.map = False
  while d.to_sign > 0:
    assert d.step() == 50
  d.map, d.current, d.next = True, 50, 0
  assert d.step(2) == 50


@pytest.mark.parametrize("current,upcoming,ends,after", [(100, 50, "dropped", 100), (100, 50, "never", 100), (100, 50, "switched", 50),
                                                         (0, 50, "dropped", 0), (50, 70, "dropped", 50)])
def test_the_end_of_a_lower_limit_is_reported_once(current, upcoming, ends, after):
  d, limits = Drive(60, current, upcoming, sign=300), []
  d.until(upcoming)
  if ends == "dropped":
    d.next = 0
  for _ in range(1200):
    limit = d.step()
    if ends == "switched" and d.to_sign < -20:
      d.current, d.next = upcoming, 0
    if d.ahead.ended:
      assert d.ahead.ended == pytest.approx(upcoming * KPH)
      limits.append(limit)
  assert limits == ([after] if upcoming == 50 else [])


def test_map_timeout():
  d = Drive(100, 100, 50, sign=1000)
  d.step(1)
  d.map = False
  d.step(40)
  assert d.limit == 100 * KPH


def test_no_limit_known_before():
  assert Drive(100, 0, 50).until(50) > 250


class TestBrake:
  def setup_method(self):
    self.brake = SpeedLimitBrake()

  def update(self, kph, target, distance=300., personality=Personality.standard, predictive=True, engaged=True, active=True, override=False):
    return self.brake.update(predictive, engaged, active, override, kph * KPH, target * KPH, distance, in_message(personality))

  def test_comfortable_when_early_enough(self):
    self.update(100, 100)
    assert self.update(100, 50) == -1.0
    assert self.update(100, 50, 600, Personality.relaxed) == -0.5
    assert self.update(100, 50, personality=Personality.aggressive) == -1.5

  def test_firmer_when_late_but_limited(self):
    self.update(100, 100)
    assert self.update(100, 50, 220) < -1.1
    assert self.update(100, 50, 20) == -1.5

  def test_comfortable_when_not_announced(self):
    self.update(100, 100)
    assert self.update(100, 50, 0) == -1.0

  @pytest.mark.parametrize("change", [{'predictive': False}, {'engaged': False}, {'override': True}, {'kph': 50}])
  def test_ends(self, change):
    self.update(100, 100)
    self.update(100, 50)
    assert self.update(**{'kph': 100, 'target': 50, **change}) == 0
    assert self.update(100, 50) == 0

  def test_only_when_accepted(self):
    self.update(100, 100)
    assert self.update(100, 50, active=False) == 0
    assert self.update(100, 50) == -1.0

  def test_not_for_higher_limits(self):
    self.update(50, 50)
    assert self.update(60, 70) == 0


def test_asks_before_the_braking_has_to_start():
  d, asked = Drive(100, 100, 50), Drive(100, 100, 50)
  update = asked.ahead.update
  asked.ahead.update = lambda *args: update(*args, True)  # ty: ignore[invalid-assignment]
  assert 2.4 < (asked.until(50) - d.until(50)) / d.v < 2.6


@pytest.mark.parametrize("set_speed,current,upcoming,ask", [(120, 120, 100, False),
                                                                  (100, 100, 50, True), (130, 120, 100, True), (70, 70, 100, False), (60, 60, 100, True)])
def test_needs_confirmation(set_speed, current, upcoming, ask):
  Params().put_bool("IsMetric", True, block=True)
  resolver = SpeedLimitResolver()
  resolver.speed_limit_final_last = current * KPH
  assert resolver._needs_confirmation(set_speed, upcoming * KPH) == ask


@pytest.mark.parametrize("before,limit,v_ego,counts,asks", [
  (120, 30, 120, False, False), (120, 60, 120, False, False), (145, 60, 130, False, False),
  (120, 30, 60, True, True),  # really slow: a ramp
  (100, 50, 100, True, True), (120, 70, 120, True, True), (145, 80, 145, True, True),
  (120, 100, 120, True, False), (120, 80, 120, True, False), (50, 100, 50, True, False), (0, 30, 100, True, False),
])
def test_large_steps_down(before, limit, v_ego, counts, asks):
  resolver = SpeedLimitResolver()
  resolver.v_ego = v_ego / 3.6
  resolver._plausible_map_limits(before / 3.6, 0.)
  assert resolver._plausible_map_limits(before / 3.6, limit / 3.6)[1] == (limit / 3.6 if counts else 0.)
  assert resolver._plausible_map_limits(limit / 3.6, 0.)[0] == (limit / 3.6 if counts else 0.)
  assert (drop_kph(before / 3.6, limit / 3.6) >= CONFIRM_DROP) == (asks or not counts)


def test_the_steps_in_between_count():
  resolver = SpeedLimitResolver()
  for limit, v_ego in ((120, 120), (100, 118), (80, 110), (60, 105)):
    resolver.v_ego = v_ego / 3.6
    assert resolver._plausible_map_limits(limit / 3.6, 0.)[0] > 0.

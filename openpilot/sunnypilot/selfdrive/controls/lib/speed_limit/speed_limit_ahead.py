"""
Predictive Speed Limit Assist (SpeedLimitAssistPredictive): act on the map's next speed limit before the car gets there.
Speed Limit Assist's own rules decide whether it's applied or the driver is asked, and are unchanged.

If the map doesn't have the announced lower limit afterwards, a higher one has to be confirmed (SpeedLimitResolver.confirm_raise).

SpeedLimitAhead switches to a lower limit early enough to reach it at the sign, with a deceleration that depends on the
driving personality, and to a higher one RAISE_LEAD_S before the sign, or a bit later for a small step, so that it isn't
reached before the sign. SpeedLimitBrake lets the planner brake that firmly.
"""
from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL

Personality = log.LongitudinalPersonality

COMFORT_DECEL = {Personality.aggressive: 1.5, Personality.standard: 1.0, Personality.relaxed: 0.5}  # m/s^2
MAX_DECEL = {Personality.aggressive: 2.0, Personality.standard: 1.5, Personality.relaxed: 1.5}  # when the limit shows up late

BRAKE_DELAY_S = 1.2  # building up the deceleration
EARLY_DECEL = 0.5  # m/s^2, for a limit the driver took early (early_limit.py), with every personality
CONFIRM_S = 2.5  # the driver is asked this much before the braking has to start
LOWER_LEAD_S = 1.5  # at least, also when there's nothing to brake
RAISE_LEAD_S = 2.5  # it takes about a second until the car noticeably speeds up
RAISE_LEAD_MIN_S = 2.0
RAISE_REACHED_M = 20.
RAISE_ACCEL = {Personality.relaxed: 0.5, Personality.standard: 1.0, Personality.aggressive: 1.6}  # m/s^2, see speed_up.py
MAP_TIMEOUT_S = 3.0  # the map updates once a second
NEAR_SIGN_M = 50.  # further away when the map drops the sign: the car took another road
SIGN_PASSED_M, SIGN_PASSED_S = 100., 4.0  # the map can take a few seconds to notice that the car passed the sign
LATE_MARGIN_M = 25.  # when braking harder than comfortable, aim for just behind the sign
REACHED = 0.3  # m/s


def brake_distance(v_ego: float, v_target: float, decel: float) -> float:
  return max(0., v_ego ** 2 - v_target ** 2) / (2. * decel) + v_ego * BRAKE_DELAY_S


def raise_distance(v_ego: float, v_target: float, accel: float) -> float:
  """How far before the sign of a higher limit the car may start to speed up"""
  needed = max(0., v_target ** 2 - v_ego ** 2) / (2. * accel)
  return min(max(needed - RAISE_REACHED_M, RAISE_LEAD_MIN_S * v_ego), RAISE_LEAD_S * v_ego)


def personality_index(personality) -> int:
  """In a message it's a capnp enum, which int() doesn't accept"""
  return getattr(personality, "raw", personality)


class SpeedLimitAhead:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.limit = 0.  # the coming limit that already counts, 0 if there is none
    self.early = 0.  # the driver already took this one
    self._current = 0.
    self.remaining = 0.  # m to its sign, negative once passed
    self.ended = 0.  # the announced lower limit that stopped counting in this frame, also if the map now has the same
    self._limit_before = 0.
    self._unconfirmed_s = 0.
    self._passed_limit = 0.
    self._next = 0.
    self._next_distance = 0.
    self._map_age = MAP_TIMEOUT_S

  @property
  def lower_limit(self) -> float:
    """The coming limit that already counts, if it's not a higher one"""
    return self.limit if self._limit_before == 0. or self.limit < self._limit_before else 0.

  @property
  def coming(self) -> tuple[float, float]:
    """The next limit and the distance to its sign, if it doesn't count yet. 0 = none"""
    known = self.limit == 0. and self._map_age < MAP_TIMEOUT_S and self._next_distance > 0. and self._next not in (self._current, self._passed_limit)
    return (self._next, self._next_distance) if known else (0., 0.)

  def is_higher(self, limit: float) -> bool:
    return 0. < self._current < limit

  def reset(self) -> None:
    ended = self.lower_limit
    self.__init__(self.dt)
    self.ended = ended

  def update(self, v_ego: float, current: float, next_limit: float, next_distance: float, map_updated: bool, target, personality,
             ask: bool = False) -> tuple[float, float]:
    """Returns the speed limit to use and the distance to its sign. target(limit): the speed to drive at that limit.
    ask: a lower limit needs the driver's confirmation first."""
    travelled = v_ego * self.dt
    self.ended = 0.
    self._current = current
    since_map = self._map_age + self.dt
    if map_updated:
      self._next, self._next_distance, self._map_age = next_limit, next_distance, 0.
    else:
      self._next_distance -= travelled
      self._map_age += self.dt

    if self._next != self._passed_limit:
      self._passed_limit = 0.

    if self.limit > 0.:
      self._track(v_ego, current, travelled, map_updated, since_map)
    if self.limit == 0. and self._map_age < MAP_TIMEOUT_S:
      self._look_ahead(v_ego, current, target, personality_index(personality), ask)

    if self.limit > 0.:
      return self.limit, max(0., self.remaining)
    return current, 0.

  def _track(self, v_ego: float, current: float, travelled: float, map_updated: bool, since_map: float) -> None:
    self.remaining -= travelled
    # the last meters only count what was driven: behind the sign the map's distance to it grows again
    if map_updated and self._next == self.limit and NEAR_SIGN_M < self.remaining and self._next_distance <= self.remaining + 30.:
      self.remaining = self._next_distance
      self._unconfirmed_s = 0.
    elif map_updated:  # a map that says nothing doesn't say that the sign is gone
      self._unconfirmed_s += min(since_map, 1.5)

    moved_on = current > 0. and current != self._limit_before
    turned_off = self.remaining > NEAR_SIGN_M and self._unconfirmed_s > MAP_TIMEOUT_S
    passed = self.remaining < -max(SIGN_PASSED_M, SIGN_PASSED_S * v_ego)
    if passed:
      self._passed_limit = self.limit
    if moved_on or turned_off or passed:
      self.ended = self.lower_limit
      self.limit = 0.

  def _look_ahead(self, v_ego: float, current: float, target, personality: int, ask: bool) -> None:
    if self._next <= 0. or self._next in (current, self._passed_limit):
      return

    v_target = target(self._next)
    start = raise_distance(v_ego, v_target, RAISE_ACCEL[personality])
    if current == 0. or self._next < current:
      decel, start = COMFORT_DECEL[personality], LOWER_LEAD_S * v_ego
      if self._next == self.early:
        decel, ask = EARLY_DECEL, False
      start = max(start, brake_distance(v_ego, v_target, decel) + (CONFIRM_S * v_ego if ask and v_ego > v_target else 0.))

    if self._next_distance <= start:
      self.limit, self.remaining, self._limit_before = self._next, self._next_distance, current
      self._unconfirmed_s = 0.


class SpeedLimitBrake:
  """The deceleration the cruise control may use to get down to a lower speed limit"""
  def __init__(self):
    self._target_prev = 0.
    self._slowing = False
    self._announced = False
    self._early = False

  def update(self, predictive: bool, engaged: bool, sla_active: bool, override: bool, v_ego: float, v_target: float, distance: float, personality,
             early: bool = False) -> float:
    """early: the braking for a limit that was taken early starts now. Returns the lowest acceleration in m/s^2, 0 for no change"""
    if early or 0. < v_target < self._target_prev:
      self._slowing, self._announced, self._early = True, distance > 0., early
    elif v_target > self._target_prev:
      self._slowing = False
    self._target_prev = v_target

    if not predictive or not engaged or override or v_ego <= v_target + REACHED:
      self._slowing = False
    if not (self._slowing and sla_active):
      return 0.

    decel = EARLY_DECEL if self._early else COMFORT_DECEL[personality_index(personality)]
    if self._announced:
      needed = (v_ego ** 2 - v_target ** 2) / (2. * (distance + LATE_MARGIN_M))
      decel = min(max(decel, needed), MAX_DECEL[personality_index(personality)])
    return -decel

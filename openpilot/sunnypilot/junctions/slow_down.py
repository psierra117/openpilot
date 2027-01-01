"""How fast the car should be at the next junction, to slow down before the driving model sees it.

For a road that ends, a stop or give way sign, a roundabout, and a road to the side while the turn signal is on. It only ever slows
down. Stopping, turning and other traffic are left to the driving model and the driver.
"""
from collections.abc import Iterable
from dataclasses import dataclass, replace

from openpilot.cereal import log
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.junctions import Listener
from openpilot.sunnypilot.junctions.roads import Junction
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import Personality, personality_index

LaneChangeState = log.LaneChangeState

KPH = 1 / 3.6
SPEED = 30. * KPH
STOP_SPEED = 20. * KPH
DECEL = {Personality.relaxed: 1.0, Personality.standard: 1.2, Personality.aggressive: 1.4}  # m/s^2
MAX_START_M = 250.  # never slows down further away
MAX_DECEL = 2.  # m/s^2, when it shows up late. If that isn't enough it's too late for this
JERK = 1.5  # m/s^3
REACTION_S = 0.5
BLINKER_S = 0.8  # on for this long
FAST = 60. * KPH
FAST_BLINKER_S = 2.8  # above that: tapped for a lane change it's on for about 2.5 s
OVERTAKING_S = 15.  # above that, after the turn signal to the other side: moving back in
KNOWN_S = 1.5  # the junctions count this long, by the driven distance. GPS can come only once a second
BLINKER_AHEAD_S = 10.  # a road to the side further away isn't meant: overtaking, or changing lanes
PASSED_M = 3.
SAME_M = 25.  # a junction this close to the expected distance is the same one
LOST_S = 3.  # the map has another road ahead by now: the car has turned off
NEARLY = 3. * KPH


@dataclass
class Target:
  speed: float  # m/s
  distance: float  # m
  blinker: bool = False  # only because of the turn signal


def needed_decel(v_ego: float, speed: float, distance: float) -> float:
  return max(0., v_ego ** 2 - speed ** 2) / (2. * max(distance, 1.))


class SlowDown:
  def __init__(self, dt: float):
    self.dt = dt
    self.target: Target | None = None  # from when the braking starts until the junction, also when the position is lost
    self._blinker, self._blinker_s = 0, 0.
    self._since = {-1: OVERTAKING_S, 1: OVERTAKING_S}  # s since the turn signal to this side
    self._junctions: list[Junction] = []
    self.ahead: list[Target] = []  # all it knows, also where the braking doesn't start yet
    self._known_s = 0.
    self._cancelled: float | None = None  # m to the junction the driver cancelled
    self._lost, self._lost_s = False, 0.  # the map doesn't have the target any more

  def reset(self) -> None:
    """Cruise is off"""
    self.target = self._cancelled = None

  def update(self, junctions: Iterable[Junction] | None, v_ego: float, blinker: int, cancel: bool, decel: float,
             changes_lane: bool = False) -> Target | None:
    """Every planner cycle. junctions: with the distances from now, None if there's nothing new. blinker: -1 left, 1 right.
    cancel: the driver wants to go on. decel: the usual one, m/s^2"""
    self._blinker_s = self._blinker_s + self.dt if blinker and blinker == self._blinker else 0.
    self._blinker = blinker
    self._since = {side: 0. if side == blinker else s + self.dt for side, s in self._since.items()}
    self._lost_s = self._lost_s + self.dt if self._lost else 0.
    self._drive(v_ego * self.dt)
    if junctions is not None:
      self._junctions, self._known_s = list(junctions), 0.
    if self.target is not None and self.target.blinker and (not blinker or changes_lane):
      self.target = None
    self.ahead = self._find(v_ego, changes_lane) if self._known_s < KNOWN_S else []
    if self._known_s < KNOWN_S:
      self._look(self.ahead, v_ego, decel, junctions is not None)
    if cancel and self.target is not None:  # also one that would start just now
      self._cancelled, self.target = self.target.distance, None
    return self.target

  def _turns(self, v_ego: float, changes_lane: bool) -> int:
    """The side the driver wants to turn to"""
    if changes_lane or self._blinker == 0:
      return 0
    if v_ego > FAST and (self._blinker_s < FAST_BLINKER_S or self._since[-self._blinker] < OVERTAKING_S):
      return 0
    return self._blinker if self._blinker_s >= BLINKER_S else 0

  def _drive(self, driven: float) -> None:
    self._known_s += self.dt
    self._junctions = [replace(j, distance=j.distance - driven) for j in self._junctions if j.distance > driven]
    if self._cancelled is not None:
      self._cancelled -= driven
      if self._cancelled < -SAME_M:
        self._cancelled = None
    if self.target is not None:
      self.target.distance -= driven
      if self.target.distance < -PASSED_M:
        self.target = None

  def _find(self, v_ego: float, changes_lane: bool) -> list[Target]:
    found = []
    blinker = self._turns(v_ego, changes_lane)
    for j in self._junctions:
      if j.ends or j.sign or j.roundabout:
        found.append(Target(STOP_SPEED if j.sign == "stop" else SPEED, j.distance))
      # the first one the car can still turn into
      if (j.left if blinker < 0 else j.right if blinker > 0 else False) and needed_decel(v_ego, SPEED, j.distance) <= MAX_DECEL:
        blinker = 0
        if j.distance <= v_ego * BLINKER_AHEAD_S:
          found.append(Target(SPEED, j.distance, blinker=True))
    return [t for t in found if self._cancelled is None or abs(t.distance - self._cancelled) > SAME_M]

  def _look(self, found: list[Target], v_ego: float, decel: float, news: bool) -> None:
    if self.target is not None:
      expected = self.target.distance
      same = [t for t in found if abs(t.distance - expected) <= SAME_M]
      if same:  # the map knows better than the driven distance
        self.target = replace(min(same, key=lambda t: (t.speed, t.blinker, abs(t.distance - expected))))
        self._lost = False
      elif news:
        self._lost = True
        if self._lost_s > LOST_S:
          self.target = None
    for t in found:
      if t.distance > MAX_START_M or v_ego <= t.speed + NEARLY or needed_decel(v_ego, t.speed, t.distance) > MAX_DECEL:
        continue
      if needed_decel(v_ego, t.speed, t.distance - REACTION_S * v_ego) < decel:
        continue
      if self.target is None or acceleration(t, v_ego) < acceleration(self.target, v_ego):
        self.target, self._lost = replace(t), False


def acceleration(target: Target, v_ego: float) -> float:
  """m/s^2, the car may not accelerate more than this"""
  if v_ego <= target.speed:
    return min(1., target.speed - v_ego)
  return -min(needed_decel(v_ego, target.speed, target.distance), MAX_DECEL)


class JunctionPlanner:
  """In plannerd. Without junctionsd, that is with the setting off, there are no junctions and it does nothing"""
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self._slow_down = SlowDown(dt)
    self._listener = Listener()

  @property
  def target(self) -> Target | None:
    return self._slow_down.target

  @property
  def ahead(self) -> list[Target]:
    return self._slow_down.ahead

  def update(self, sm, engaged: bool, go_on: bool, a_prev: float) -> float | None:
    """engaged: cruise is on, also while the driver presses the gas.
    go_on: the driver pressed a button for more speed. a_prev: the last acceleration the car was asked for.
    Returns the most the car may accelerate, None without a junction"""
    CS = sm['carState']
    news = self._listener.take()
    if not engaged:
      self._slow_down.reset()
    junctions = None
    if news is not None and engaged:
      junctions = [replace(j, distance=j.distance - CS.vEgo * news[1]) for j in news[0]]
    blinker = int(CS.rightBlinker) - int(CS.leftBlinker)
    # not preLaneChange: that's every turn signal
    changes_lane = sm['modelV2'].meta.laneChangeState in (LaneChangeState.laneChangeStarting, LaneChangeState.laneChangeFinishing)
    decel = DECEL[personality_index(sm['selfdriveState'].personality)]
    target = self._slow_down.update(junctions, CS.vEgo, blinker, go_on or CS.gasPressed, decel, changes_lane)
    if target is None:
      return None
    return max(acceleration(target, CS.vEgo), a_prev - JERK * self.dt)  # comes gradually

  def publish(self, junction) -> None:
    if self.target is not None:
      junction.active, junction.blinker = True, self.target.blinker
      junction.speed, junction.distance = float(self.target.speed), float(self.target.distance)

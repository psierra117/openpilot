"""Traffic Sign Recognition's side of Speed Limit Assist (TrafficSignRecognition: assist).

A limit read by the camera takes the place of the car's own speed limit (Speed Limit Source "Car State"), but nothing happens
without the driver: each one is offered and has to be confirmed, also above the speed from which Speed Limit Assist changes
the speed by itself. Not reacting declines it, and Speed Limit Assist goes on as if the sign hadn't been there. When a
confirmed limit ends, the map's limit has to be confirmed too: the car never speeds up by itself because of the camera.
If the map says the same as the sign, it's a map limit like any other.
"""
import json
import math
from collections import deque
from dataclasses import dataclass, field

from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Policy
from openpilot.sunnypilot.tsr import SERVICE, Mode, get_mode

Source = custom.LongitudinalPlanSP.SpeedLimit.Source
State = custom.LongitudinalPlanSP.SpeedLimit.AssistState

STEADY_S = 1.0  # Speed Limit Assist and the set speed have to be settled before a sign is offered
SECOND_PAUSE_S = 2.0  # between two limits at the same place
NEWER_PAUSE_S = 1.0  # a button pressed for the last question isn't an answer to the next one
STALE_S = 2.0  # without messages nothing new is offered
OFFER_WITHIN_M = 1000.  # a sign that couldn't be offered by then is forgotten
MAP_AHEAD_M = 200.  # the map has the same limit this near ahead: it's the same sign
MAP_LAG_M = 200.  # the map can notice the sign later than the camera
ROAD_LAG_M = 100.
TURN = math.radians(45.)  # since the sign, onto another road: it was for the old one
DECLINED_M = 1000.  # the same limit again: on the other side, behind the junction, or repeated (every 400 to 760 m)
OVERRIDE_S = 15.  # another set speed this soon after confirming: the driver changed their mind
RAISE_AGREEMENT = 0.85  # a higher limit needs surer pictures than a lower one
# exit: 40 beside the motorway while passing with 120. Only believed once the driver really slows down
EXIT_MAX, EXIT_STEP, EXIT_TOO_FAST, EXIT_M = 60, 50, 30, 500.


@dataclass
class Sign:
  id: int
  limit: int  # km/h
  length: float = 0.  # m it's valid for, 0 = until something else ends it
  wait: float = 0.  # m to where it starts
  second: bool = False
  driven: float = 0.  # m since the sign
  turned: float = 0.  # rad since the sign
  road: str = ""  # at the sign
  data: dict = field(default_factory=dict)

  @property
  def ms(self) -> float:
    return self.limit * CV.KPH_TO_MS


@dataclass
class Before:
  """What an offer interrupted, to go on with if it's declined"""
  state: int
  limit_prev: float
  limit_last: float
  final_last: float
  set_speed: int
  confirmed: bool  # a limit read by the camera was in use


class CameraLimit:
  def __init__(self, params: Params | None = None, supported: bool = True):
    self.params = params or Params()
    self.supported = supported  # not if the car's own cruise control decides about the speed, the driver couldn't confirm there
    self.broken = self._just_broken = False
    self.mode = Mode.off
    self.frame = 0
    self.last_id = 0
    self.message_age = STALE_S
    self.reactions: deque[tuple[int, str]] = deque(maxlen=8)
    self._mono_time = 0
    self._reset()

  def _reset(self) -> None:
    self.pending: list[Sign] = []
    self.offer: Sign | None = None
    self.accepted: Sign | None = None
    self.before: Before | None = None
    self.suspected: tuple[Sign, float, int] | None = None  # (exit sign?, m driven, speed at the sign)
    self.declined: tuple[int, float] | None = None  # (limit, m driven since)
    self.steady = self.pause = 0.
    self.accepted_s = OVERRIDE_S
    self.accepted_set_speed = 0
    self.set_speed = 0
    self.map_limit = 0  # the last one the map knew
    self.road = ""
    self.ended = False  # a confirmed limit ended: the map's next limit needs a confirmation
    self.taken_over = False  # by the same limit of the map
    self._state = State.disabled

  # what the resolver and Speed Limit Assist use

  @property
  def limit(self) -> float:
    sign = self.offer or self.accepted
    return sign.ms if sign and self.mode == Mode.assist else 0.

  @property
  def force_confirm(self) -> bool:
    return self.offer is not None or self.ended

  @property
  def limit_before_offer(self) -> float | None:
    """While a limit is only offered: the one still in use, 0 = none"""
    return self.before.limit_last if self.before is not None else None

  def react(self, sign: Sign, reaction: str) -> None:
    self.reactions.append((sign.id, reaction))

  def update(self, sm, resolver, sla, dt: float = DT_MDL) -> None:
    """Before the resolver. resolver and sla are still in the last frame's state"""
    if self.broken:
      # as below, then the map's limits work as usual again. Right after the error the resolver can still have the camera's limit
      self.ended = self.ended and (self._just_broken or resolver.speed_limit <= 0.)
      self._just_broken = False
      return
    self._guard(resolver, sla, self._update, sm, resolver, sla, dt)

  def _guard(self, resolver, sla, func, *args) -> bool:
    """plannerd must go on, whatever happens here"""
    try:
      func(*args)
      return True
    except Exception:
      self.turn_off(resolver, sla)
      return False

  def turn_off(self, resolver, sla) -> None:
    """Any error: Speed Limit Assist goes on without the camera"""
    cloudlog.exception("camera limit: turned off after an error")
    self.broken = self._just_broken = True
    before = self.before
    had_limit = self.accepted is not None or self.ended or (before is not None and before.confirmed)
    self._reset()
    self.mode = Mode.off
    self.ended = had_limit
    if before is not None:
      self._restore(before, resolver, sla, False)

  def _update(self, sm, resolver, sla, dt: float) -> None:
    self.ended = self.ended and resolver.speed_limit <= 0.  # until there is one
    self.taken_over = False
    if self.frame % int(3. / DT_MDL) == 0:
      self.mode = get_mode(self.params)
    self.frame += 1

    v_ego = resolver.v_ego
    set_speed = round(sla.v_cruise_cluster * CV.MS_TO_KPH)
    self._after_last_frame(resolver, sla, set_speed, dt)

    new = self._receive(sm, dt)
    if self.mode != Mode.assist or not self.supported or not sla.enabled:
      for sign in new:
        if sign.limit:
          self.react(sign, "shown")
      self._stop(resolver, sla)
      return

    step = v_ego * dt
    map_data, map_known = sm['liveMapDataSP'], resolver.map_known
    current = round(map_data.speedLimit * CV.MS_TO_KPH) if map_known and map_data.speedLimitValid else 0
    if current and not resolver.plausible(map_data.speedLimit):
      current = 0
    ahead = round(map_data.speedLimitAhead * CV.MS_TO_KPH) if map_known and map_data.speedLimitAheadValid and \
      map_data.speedLimitAheadDistance < MAP_AHEAD_M else 0
    # carState.yawRate stays 0 on MQB cars
    turned = sm['controlsState'].curvature * step
    self._drive(step, turned, map_data.roadName if map_known else "", 0 if resolver.policy == Policy.car_state_only else current)
    if self.offer is not None and self._turned_off(self.offer):
      self.react(self.offer, "shown")
      self._end_offer(resolver, sla)
    for sign in new:
      if not sign.limit and not sign.data["other_lane"] and self.offer is not None:
        self.react(self.offer, "superseded")
        self._end_offer(resolver, sla)
      self._judge(sign, v_ego * CV.MS_TO_KPH)
    self._exit_sign(step, v_ego * CV.MS_TO_KPH)
    self._newer_than_offer(resolver, sla)

    known = set() if resolver.policy == Policy.car_state_only else {current, ahead, round(resolver.limit_solutions[Source.map] * CV.MS_TO_KPH)} - {0}
    if self.offer is not None and self.offer.limit in known:
      self.react(self.offer, "map_agrees")
      self._end_offer(resolver, sla)
      self._drop_accepted()
    self.pending = [s for s in self.pending if not self._forget(s)]
    self._next(known, sla, resolver, set_speed)

  # Speed Limit Assist's answer to an offer

  def _after_last_frame(self, resolver, sla, set_speed: int, dt: float) -> None:
    self.steady = self.steady + dt if sla.state == self._state and set_speed == self.set_speed else 0.
    self.pause = max(0., self.pause - dt)
    self.accepted_s += dt
    changed = set_speed != self.set_speed
    self._state, self.set_speed = sla.state, set_speed

    if self.offer is not None:
      offer = self.offer
      target = round(resolver.speed_limit_final * CV.MS_TO_KPH)
      if sla.state in (State.active, State.adapting):
        assert self.before is not None
        self.react(offer, "already_set" if self.before.set_speed == target else "accepted")
        self.accepted, self.offer, self.before = offer, None, None
        self.accepted_s, self.accepted_set_speed = 0., target
        self.declined, self.pause, self.ended = None, SECOND_PAUSE_S, False
      elif sla.state == State.disabled:
        if self.before is not None and sla.long_enabled:
          self.before.set_speed = set_speed  # still engaging
        else:  # disengaged: offered again when engaged
          self.pending.insert(0, offer)
          self._end_offer(resolver, sla)
      elif changed or sla.state != State.preActive:
        self.react(offer, "rejected" if changed else "expired")
        self.declined = (offer.limit, 0.)
        self._end_offer(resolver, sla)
    elif self.accepted is not None and changed and self.accepted_s < OVERRIDE_S and set_speed != self.accepted_set_speed and \
        sla.state != State.disabled and self.accepted_s > 1.:
      self.react(self.accepted, "overridden")
      self.accepted_s = OVERRIDE_S

  def _end_offer(self, resolver, sla) -> None:
    before, self.offer, self.before = self.before, None, None
    self.pause = SECOND_PAUSE_S
    if before is not None:
      self.ended = self.ended or (before.confirmed and self.accepted is None)
      self._restore(before, resolver, sla, self.set_speed != before.set_speed)

  @staticmethod
  def _restore(before: Before, resolver, sla, set_speed_changed: bool) -> None:
    resolver.speed_limit_last, resolver.speed_limit_final_last = before.limit_last, before.final_last
    sla.speed_limit_prev = before.limit_prev
    if sla.state != State.disabled:
      sla.state = State.inactive if set_speed_changed and before.state != State.disabled else before.state

  # signs

  def _receive(self, sm, dt: float) -> list[Sign]:
    self.message_age += dt
    if sm.logMonoTime[SERVICE] == self._mono_time or not sm.seen[SERVICE]:
      return []
    self._mono_time, self.message_age = sm.logMonoTime[SERVICE], 0.
    new = []
    for data in json.loads(bytes(sm[SERVICE])).get("signs", []):
      if data["id"] > self.last_id and data["kind"] in ("limit", "end"):
        self.last_id = data["id"]
        new.append(Sign(data["id"], int(data["limit"]), length=float(data["length"]), wait=float(data["distance"]), second=bool(data["second"]), road=self.road,
                        data=data))
    return new

  def _judge(self, sign: Sign, kph: float) -> None:
    """A sign the car just passed"""
    if not sign.second:
      for old in self.pending:
        self.react(old, "superseded")
      self.pending = []
    if not sign.limit:
      if not sign.data["other_lane"]:
        self._drop_accepted()
      return
    if sign.wait < 0.:  # it starts further ahead, nobody knows where
      self.react(sign, "shown")
      return

    data, held = sign.data, self.accepted.limit if self.accepted else 0
    if held and sign.limit > held and ((data["left"] and not data["both_sides"] and not data["overhead"]) or data["agreement"] < RAISE_AGREEMENT):
      self.react(sign, "shown")  # only on the left: for the main road, the car is beside it
      return
    now = held or self.map_limit or kph
    at_exit = not data["both_sides"] and not data["overhead"] and sign.limit <= EXIT_MAX and now - sign.limit >= EXIT_STEP and \
      kph > sign.limit + EXIT_TOO_FAST
    if (data["other_lane"] or at_exit or data.get("implausible")) and sign.limit != held:
      if self.suspected is not None:
        self.react(self.suspected[0], "shown")
      self.suspected = (sign, 0., round(kph))
      return
    if self.declined is not None and self.declined[0] == sign.limit:
      self.react(sign, "shown")
      self.declined = (sign.limit, 0.)
      return
    self.pending.append(sign)

  def _exit_sign(self, step: float, kph: float) -> None:
    if self.suspected is None:
      return
    sign, driven, kph_before = self.suspected
    self.suspected = (sign, driven + step, kph_before)
    if kph <= sign.limit + 20 and kph <= kph_before - 10:
      self.pending, self.suspected = [sign], None
    elif driven > EXIT_M:
      self.react(sign, "shown")
      self.suspected = None

  def _newer_than_offer(self, resolver, sla) -> None:
    """The driver is still asked about a sign, and the car passed the next one"""
    newer = next((s for s in self.pending if not s.second and s.driven >= s.wait and self.offer is not None and s.id > self.offer.id), None)
    if newer is None or self.offer is None:
      return
    if newer.limit == self.offer.limit:
      self.pending.remove(newer)
      self.react(newer, "shown")
    else:
      self.react(self.offer, "superseded")
      self._end_offer(resolver, sla)
      self.pause = NEWER_PAUSE_S

  def _turned_off(self, sign: Sign) -> bool:
    return bool(sign.road and self.road and sign.road != self.road) and abs(sign.turned) > TURN

  def _drive(self, step: float, turned: float, road: str, current: int) -> None:
    for sign in (*self.pending, self.offer, self.accepted):
      if sign is not None:
        sign.driven += step
        sign.turned += turned
    if self.declined is not None:
      self.declined = (self.declined[0], self.declined[1] + step) if self.declined[1] < DECLINED_M else None

    other_road = bool(road and self.road and road != self.road)
    other_limit = bool(current and self.map_limit and current != self.map_limit)
    self.road, self.map_limit = road or self.road, current or self.map_limit
    sign = self.accepted
    if sign is None:
      return
    if current == sign.limit:
      self.accepted, self.taken_over = None, True
    elif self._turned_off(sign) or (other_road and sign.driven > ROAD_LAG_M) or (other_limit and sign.driven > MAP_LAG_M) or \
        (sign.length and sign.driven > 1.1 * sign.length + 30.):
      self._drop_accepted()

  def _drop_accepted(self) -> None:
    if self.accepted is not None:
      self.accepted, self.ended = None, True

  def _forget(self, sign: Sign) -> bool:
    if sign.driven < sign.wait + OFFER_WITHIN_M and not self._turned_off(sign) and self.message_age < STALE_S:
      return False
    self.react(sign, "shown")
    return True

  def _next(self, known: set, sla, resolver, set_speed: int) -> None:
    sign = next((s for s in self.pending if s.driven >= s.wait), None)
    if sign is None or self.offer is not None:
      return
    if sign.limit in known and not sign.second:
      self.pending.remove(sign)
      self.react(sign, "map_agrees")
      self._drop_accepted()
      return
    if self.accepted is not None and self.accepted.limit == sign.limit:
      self.pending.remove(sign)
      self.react(sign, "already_set")
      sign.wait, sign.driven = 0., 0.
      self.accepted = sign
      return
    engaging = sla.state == State.disabled and sla.long_enabled
    if not engaging and (sla.state in (State.disabled, State.preActive) or self.steady < STEADY_S or self.pause > 0. or (self.ended and known)):
      return
    self.pending.remove(sign)
    sign.driven, sign.wait = sign.driven - sign.wait, 0.
    self.before = Before(sla.state, sla.speed_limit_prev, resolver.speed_limit_last, resolver.speed_limit_final_last, set_speed,
                         self.accepted is not None or self.ended)
    self.offer = sign

  def hand_over(self, sm, resolver, sla) -> None:
    """Between the resolver and Speed Limit Assist"""
    if not self._guard(resolver, sla, self._hand_over, sm, resolver, sla):
      resolver.update(resolver.v_ego, sm)  # it still has the camera's limit, which nobody would ask about now

  def _hand_over(self, sm, resolver, sla) -> None:
    if self.accepted is not None and self.offer is None and resolver.source == Source.map and abs(resolver.speed_limit - self.accepted.ms) > 0.3:
      self._drop_accepted()  # the Speed Limit Source prefers the map's limit now. Without this, switching between them could raise the speed unasked
    if (self.force_confirm or resolver.force_confirm) and resolver.speed_limit != sla.speed_limit_prev:
      sla.forget_buttons(sm['selfdriveStateSP'].buttonsPressed)
    if self.ended and resolver.speed_limit <= 0.:
      sla.speed_limit_prev = resolver.speed_limit  # nothing to ask about, the map has no limit here
    # the map now has the limit that was confirmed: nothing to ask or to tell
    if self.taken_over and abs(resolver.speed_limit - sla.speed_limit_prev) < 0.3:
      sla.speed_limit_prev = resolver.speed_limit

  def not_chosen(self, resolver, sla) -> None:
    """The Speed Limit Source prefers the map's limit: an offer is pointless"""
    self._guard(resolver, sla, self._not_chosen, resolver, sla)

  def _not_chosen(self, resolver, sla) -> None:
    if self.offer is not None:
      self.react(self.offer, "shown")
      if self.accepted is not None and self.offer.limit > self.accepted.limit:
        self._drop_accepted()  # the sign ended it
      self._end_offer(resolver, sla)

  def publish(self, msg, resolver, sla) -> None:
    self._guard(resolver, sla, self._publish, msg)

  def _publish(self, msg) -> None:
    offer_id, reactions = self.offer.id if self.offer else 0, [{"id": sign_id, "reaction": reaction} for sign_id, reaction in self.reactions]
    msg.reactions = reactions
    msg.offerId = offer_id

  def _stop(self, resolver, sla) -> None:
    for sign in self.pending:
      self.react(sign, "shown")
    self.pending, self.suspected = [], None
    if self.offer is not None:
      self.react(self.offer, "shown")
      self._end_offer(resolver, sla)
    self._drop_accepted()

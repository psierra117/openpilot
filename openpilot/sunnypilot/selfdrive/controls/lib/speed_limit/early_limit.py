"""Take the map's next limit before Speed Limit Assist asks about it, with RESUME of the MQB stock ACC buttons.

A lower one is offered from EARLY_S before the gentle braking has to start, a higher one from EARLY_S before its sign. Once
taken nothing happens until then: the car is at the lower speed at the sign, and speeds up just before it.
Changing the set speed or turning cruise off takes it back, and so does the map when it drops the limit.
"""
from openpilot.cereal import custom
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Policy
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import EARLY_DECEL, MAP_TIMEOUT_S, brake_distance

Source = custom.LongitudinalPlanSP.SpeedLimit.Source
State = custom.LongitudinalPlanSP.SpeedLimit.AssistState
EarlyState = custom.LongitudinalPlanSP.SpeedLimit.EarlyState

EARLY_S = 10.
MIN_SPEED = 5.  # m/s


def same(a: float, b: float) -> bool:
  return abs(a - b) < 0.1


class EarlyLimit:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.offered = 0.  # m/s, without the offset, 0 = none
    self.accepted = 0.
    self._set_speed = 0
    self._missing_s = 0.

  @property
  def limit(self) -> float:
    return self.accepted or self.offered

  @property
  def state(self):
    return EarlyState.accepted if self.accepted > 0. else EarlyState.available if self.offered > 0. else EarlyState.none

  def update(self, resolver, sla, resume_released: bool) -> None:
    """Before the resolver. resolver and sla are still in the last frame's state"""
    set_speed = sla.v_cruise_cluster_conv
    engaged = sla.long_enabled and sla.enabled and sla.state != State.disabled
    usable = engaged and resolver.predictive and sla.resume_confirms

    if self.accepted > 0.:
      self._keep(resolver, usable and set_speed == self._set_speed)
    elif self.offered > 0. and resume_released and usable and set_speed == self._set_speed:  # what card saw as well: it didn't add a step
      self.accepted, self._missing_s = self.offered, 0.
      sla.forget_resume()
    self._set_speed = set_speed
    self.offered = self._get_offer(resolver, sla) if usable and self.accepted == 0. else 0.
    resolver.ahead.early = self.accepted

  def _keep(self, resolver, usable: bool) -> None:
    ahead = resolver.ahead
    known = same(ahead.limit, self.accepted) if ahead.limit > 0. else same(ahead.coming[0], self.accepted)
    self._missing_s = 0. if known else self._missing_s + self.dt
    if not usable or self._missing_s > MAP_TIMEOUT_S:
      self.accepted = 0.

  def _get_offer(self, resolver, sla) -> float:
    limit, distance = resolver.ahead.coming
    if limit <= 0. or sla.state == State.preActive or not resolver.map_known or resolver.v_ego < MIN_SPEED:
      return 0.
    # another source would win against the map
    car, policy = resolver.limit_solutions[Source.car], resolver.policy
    if policy == Policy.car_state_only or (car > 0. and (policy == Policy.car_state_priority or (policy == Policy.combined and car <= limit))):
      return 0.
    target, higher = resolver.get_target_speed(limit), resolver.ahead.is_higher(limit)
    change = sla.to_display(target) - sla.v_cruise_cluster_conv
    if change == 0 or (change > 0) != higher:
      return 0.
    near = distance <= (0. if higher else brake_distance(resolver.v_ego, target, EARLY_DECEL)) + EARLY_S * resolver.v_ego
    return limit if near or same(limit, self.offered) else 0.

  def takes_over(self, resolver) -> bool:
    """After the resolver: the change starts now, without a question"""
    return self.accepted > 0. and resolver.source == Source.map and same(resolver.speed_limit, self.accepted)

  def done(self) -> None:
    self.accepted = 0.

"""Speed Lock in this fork (selfdrive/car/speed_lock.py), more careful than the original:
- the model is never overridden while a car ahead is seen, or was in the last LEAD_KEEP_S. The original also speeds up
  behind a car that leaves room, relying on a closing guard that isn't in this fork
- never overridden while openpilot or Smart Cruise Control (vision, map) slows for a curve
- it doesn't come back by itself after a red light
- people and bikes ahead aren't detected
"""
import numpy as np

from openpilot.cereal import custom
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.car import speed_lock
from openpilot.selfdrive.modeld.constants import ModelConstants


LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource
SCC_SOURCES = (LongitudinalPlanSource.sccVision, LongitudinalPlanSource.sccMap)


def log_event(event: dict) -> None:
  cloudlog.event("speed_lock", **event)


class PlannerHoldSP(speed_lock.PlannerHold):
  def __init__(self, dt: float, **kwargs):
    # settings: (back on after a red light, people ahead end it)
    super().__init__(dt=dt, log=log_event, settings=lambda: (False, False), **kwargs)

  def _track_gap(self, lead_present, d_rel, v_ego) -> None:
    self.pulling_away = False

  def _track_room(self, lead_present, d_rel, v_ego, v_lead, a_lead) -> None:
    self._no_room()

  def update_from_sm(self, sm, v_ego: float, reset: bool, resolver, camera_limit=None) -> float | None:
    """Every planner cycle: the held speed (m/s) while a lock is on, else None."""
    self.observe(v_ego)
    if reset:
      self.reset()
      return None
    lead = sm['radarState'].leadOne
    limit = resolver.speed_limit_last if resolver.speed_limit_last_valid else None
    if camera_limit is not None and camera_limit.limit_before_offer is not None:
      limit = camera_limit.limit_before_offer  # a limit the driver hasn't confirmed changes nothing
    return self.update(v_ego, sm['carState'].gasPressed, lead.present, lead.dRel, speed_limit=limit)

  def lift_e2e(self, model, a_model: float, a_cruise: float, v_hold: float, curve_offset: float, source) -> float:
    if curve_offset != 0.0 or source in SCC_SOURCES:
      return a_model
    v = np.asarray(model.velocity.x)
    if v.size != len(ModelConstants.T_IDXS):  # no plan: nothing is lifted
      return a_model
    plan_min_v = float(v[np.asarray(ModelConstants.T_IDXS) <= speed_lock.PLAN_S].min())
    return self.lift(a_model, a_cruise, plan_min_v, v_hold, bool(v.min() < speed_lock.STOP_V))

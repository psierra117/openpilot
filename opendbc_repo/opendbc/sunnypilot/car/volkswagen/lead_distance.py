"""Where a cluster with needles shows the car ahead: 1 is right in front of the own car, 15 far away

The time gap decides, so the car stands on the line of the chosen following distance once openpilot follows at it: 1.25, 1.45 and
1.75 s are steps 1, 3 and 5 of the cluster's scale. It's shown as soon as the car ahead is detected, with and without cruise.
"""
import math

import numpy as np

RESERVE = 6.  # m, openpilot keeps this in addition to the time gap
MIN_SPEED = 5.  # m/s, below it the distance decides
TIME_GAPS = (0.5, 1.25, 1.45, 1.75, 2.2)  # s
POSITIONS = (1, 3, 8, 13, 15)
SMOOTHING_S = 1.
HYSTERESIS = 0.8  # positions
HOLD_S = 0.5  # without the car ahead, so it doesn't blink


class LeadDistance:
  def __init__(self, dt: float):
    self.dt = dt
    self._gap = 0.
    self._position = 0
    self._lost_s = 0.

  def update(self, CC_SP, v_ego: float) -> int:
    """The position to show, 0 without a car ahead"""
    lead = next((l for l in (CC_SP.leadOne, CC_SP.leadTwo) if l.status and math.isfinite(l.dRel)), None)
    if lead is None or not math.isfinite(v_ego):
      self._lost_s += self.dt
      if self._lost_s > HOLD_S:
        self._position = 0
      return self._position

    self._lost_s = 0.
    gap = max(lead.dRel - RESERVE, 0.) / max(v_ego, MIN_SPEED)
    is_new = self._position == 0
    self._gap = gap if is_new else self._gap + (gap - self._gap) * min(self.dt / SMOOTHING_S, 1.)
    position = float(np.interp(self._gap, TIME_GAPS, POSITIONS))
    if is_new or abs(position - self._position) > HYSTERESIS:
      self._position = round(position)
    return self._position

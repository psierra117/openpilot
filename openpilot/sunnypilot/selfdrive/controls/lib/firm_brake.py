"""Brake firmer down to the set speed: + and then - within FIRM_WITHIN_S, with the MQB stock ACC buttons.

A lower set speed alone always slows the car gently. This is for when that isn't enough. It ends at the set speed, with the
next change of it, with the gas pedal and when cruise turns off.
"""
from openpilot.common.realtime import DT_MDL

FIRM_DECEL = 1.0  # m/s^2
FIRM_WITHIN_S = 2.0
DELAY_S = 0.3  # between a button and the set speed, they come in different messages
START, END = 1.0, 0.3  # m/s over the set speed


class FirmBrake:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.active = False
    self._set_speed = 0.
    self._forget()

  def _forget(self) -> None:
    self.active = False
    self._before = 0.  # the set speed before the last +, 0 = there was none
    self._since_raise = self._since_plus = self._since_minus = self._since_lowered = float('inf')

  def update(self, enabled: bool, override: bool, v_ego: float, set_speed: float, plus: bool, minus: bool) -> float:
    """plus, minus: released since the last frame. Returns the lowest acceleration in m/s^2, 0 for no change"""
    self._since_raise += self.dt
    self._since_lowered += self.dt
    self._since_plus = 0. if plus else self._since_plus + self.dt
    self._since_minus = 0. if minus else self._since_minus + self.dt
    previous, self._set_speed = self._set_speed, set_speed
    if not enabled or override:
      self._forget()
      return 0.

    if set_speed > previous + 0.1:
      self.active = False
      self._before, self._since_raise, self._since_lowered = previous, 0., float('inf')
    elif set_speed < previous - 0.1:
      self.active = False
      if self._since_raise <= FIRM_WITHIN_S and set_speed <= self._before + 0.1:
        self._since_lowered = 0.
      self._since_raise = float('inf')

    # only the driver's buttons, not a set speed that Speed Limit Assist or Speed Lock changed
    if self._since_lowered <= DELAY_S and self._since_minus <= DELAY_S and self._since_plus <= FIRM_WITHIN_S + 2 * DELAY_S:
      self.active, self._since_lowered = v_ego > set_speed + START, float('inf')
    if v_ego <= set_speed + END:
      self.active = False
    return -FIRM_DECEL if self.active else 0.

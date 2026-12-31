"""Brake down to the set speed as firmly as the driving personality says, with the MQB stock ACC buttons.

Lowering the set speed with - or SET uses SET_DECEL. + and then - within FIRM_WITHIN_S is for when that isn't enough:
FIRM_DECEL. It ends at the set speed, with the next change of it, with the gas pedal and when cruise turns off.

Turning cruise on with a set speed that is clearly lower, for example preselected before a town, uses FIRM_DECEL as well. That goes
on when the driver lowers the set speed further.
"""
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import Personality, personality_index

SET_DECEL = {Personality.relaxed: 0.5, Personality.standard: 0.7, Personality.aggressive: 1.0}  # m/s^2
FIRM_DECEL = {Personality.relaxed: 1.0, Personality.standard: 1.2, Personality.aggressive: 1.5}
FIRM_WITHIN_S = 2.0
DELAY_S = 0.3  # between a button and the set speed, they come in different messages
HELD_S = 0.6  # a held button repeats its step every 0.5 s and counts when it's released
START, END = 1.0, 0.3  # m/s over the set speed
RESUME_START = 10 / 3.6  # m/s, when cruise is turned on


class FirmBrake:
  def __init__(self, dt: float = DT_MDL):
    self.dt = dt
    self.active = False
    self._set_speed = 0.
    self._enabled = False
    self._forget()

  def _forget(self) -> None:
    self.active = False  # + and then -
    self.lowered = False  # - or SET alone
    self.resumed = False  # cruise turned on far above the set speed
    self._before = 0.  # the set speed before the last +, 0 = there was none
    self._since_raise = self._since_plus = self._since_minus = self._since_lowered = self._since_change = float('inf')

  def update(self, enabled: bool, override: bool, v_ego: float, set_speed: float, plus: bool, minus: bool, personality) -> float:
    """plus, minus: released since the last frame. Returns the lowest acceleration in m/s^2, 0 for no change"""
    self._since_raise += self.dt
    self._since_lowered += self.dt
    self._since_change += self.dt
    self._since_plus = 0. if plus else self._since_plus + self.dt
    self._since_minus = 0. if minus else self._since_minus + self.dt
    turned_on, self._enabled = enabled and not self._enabled, enabled
    previous, self._set_speed = self._set_speed, set_speed
    if not enabled or override:
      self._forget()
      return 0.

    if set_speed > previous + 0.1:
      self.active = self.lowered = self.resumed = False
      self._before, self._since_raise, self._since_lowered, self._since_change = previous, 0., float('inf'), float('inf')
    elif set_speed < previous - 0.1:
      self.active = self.lowered = False
      self._since_change = 0.
      if self._since_raise <= FIRM_WITHIN_S and set_speed <= self._before + 0.1:
        self._since_lowered = 0.
      self._since_raise = float('inf')

    # only the driver's buttons, not a set speed that Speed Limit Assist or Speed Lock changed
    if self._since_lowered <= DELAY_S and self._since_minus <= DELAY_S and self._since_plus <= FIRM_WITHIN_S + 2 * DELAY_S:
      self.active, self._since_lowered = v_ego > set_speed + START, float('inf')
    if self._since_change <= HELD_S and self._since_minus <= DELAY_S:
      self.lowered, self._since_change = v_ego > set_speed + START, float('inf')
    if turned_on and v_ego >= set_speed + RESUME_START:
      self.resumed = True
    if v_ego <= set_speed + END:
      self.active = self.lowered = self.resumed = False
    decel = FIRM_DECEL if self.active or self.resumed else SET_DECEL
    return -decel[personality_index(personality)] if self.active or self.lowered or self.resumed else 0.

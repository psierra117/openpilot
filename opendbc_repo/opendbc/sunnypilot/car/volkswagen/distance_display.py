"""When the cluster shows the following distance, like the original ACC: for 2 s after cruise was turned on or the distance changed"""

SHOW_S = 2.


class DistanceDisplay:
  def __init__(self, dt: float):
    self.dt = dt
    self._engaged = False
    self._distance: int | None = None
    self._left_s = 0.

  def update(self, engaged: bool, available: bool, distance: int) -> bool:
    self._left_s = max(0., self._left_s - self.dt)
    if (engaged and not self._engaged) or self._distance not in (None, distance):
      self._left_s = SHOW_S
    self._engaged, self._distance = engaged, distance
    return available and self._left_s > 0.

"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
from openpilot.common.constants import CV

LIMIT_ADAPT_ACC = -1.  # m/s^2 Ideal acceleration for the adapting (braking) phase when approaching speed limits.
LIMIT_MAX_MAP_DATA_AGE = 10.  # s Maximum time to hold to map data, then consider it invalid inside limits controllers.

# Speed Limit Assist constants
PCM_LONG_REQUIRED_MAX_SET_SPEED = {
  True: (33.3333, 36.1111),  # km/h, (120, 130)
  False: (31.2928, 35.7632),  # mph, (70, 80)
}

CONFIRM_SPEED_THRESHOLD = {
  True: 70,   # km/h, upstream has 80: many German country roads went from 80 to 70
  False: 50,  # mph
}

# Plausibility: limits go down in steps, 120 - 100 - 80 - 60. All in km/h
CONFIRM_DROP = 50  # from the map in one step: always asks. 100 - 50 at a town sign is normal
IMPLAUSIBLE_DROP = 60  # in one step, while the car is still much faster than that
TOO_FAST = 40
NO_LIMIT = 130  # the German advisory speed, for roads without a limit


def drop_kph(before: float, limit: float) -> int:
  """Both in m/s. 0 if there was no limit before"""
  return round(min(before * CV.MS_TO_KPH, NO_LIMIT) - limit * CV.MS_TO_KPH) if before > 0. else 0

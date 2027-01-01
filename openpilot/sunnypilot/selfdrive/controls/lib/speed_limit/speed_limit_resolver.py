"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""
import time

import openpilot.cereal.messaging as messaging
from openpilot.cereal import custom
from openpilot.common.constants import CV
from openpilot.common.gps import get_gps_location_service
from openpilot.common.params import Params
from openpilot.common.realtime import DT_MDL
from openpilot.sunnypilot import PARAMS_UPDATE_PERIOD, get_sanitize_int_param
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit import CONFIRM_DROP, CONFIRM_SPEED_THRESHOLD, IMPLAUSIBLE_DROP, \
                                                                          LIMIT_ADAPT_ACC, LIMIT_MAX_MAP_DATA_AGE, TOO_FAST, drop_kph
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode, Policy, OffsetType
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import SpeedLimitAhead

SpeedLimitSource = custom.LongitudinalPlanSP.SpeedLimit.Source

ALL_SOURCES = tuple(SpeedLimitSource.schema.enumerants.values())


class SpeedLimitResolver:
  limit_solutions: dict[custom.LongitudinalPlanSP.SpeedLimit.Source, float]
  distance_solutions: dict[custom.LongitudinalPlanSP.SpeedLimit.Source, float]
  v_ego: float
  speed_limit: float
  speed_limit_last: float
  speed_limit_final: float
  speed_limit_final_last: float
  distance: float
  source: custom.LongitudinalPlanSP.SpeedLimit.Source
  speed_limit_offset: float

  def __init__(self):
    self.params = Params()
    self.frame = -1

    self._gps_location_service = get_gps_location_service(self.params)
    self.limit_solutions = {}  # Store for speed limit solutions from different sources
    self.distance_solutions = {}  # Store for distance to current speed limit start for different sources

    self.policy = self.params.get("SpeedLimitPolicy", return_default=True)
    self.policy = get_sanitize_int_param(
      "SpeedLimitPolicy",
      Policy.min().value,
      Policy.max().value,
      self.params
    )
    self._policy_to_sources_map = {
      Policy.car_state_only: [SpeedLimitSource.car],
      Policy.map_data_only: [SpeedLimitSource.map],
      Policy.car_state_priority: [SpeedLimitSource.car, SpeedLimitSource.map],
      Policy.map_data_priority: [SpeedLimitSource.map, SpeedLimitSource.car],
      Policy.combined: [SpeedLimitSource.car, SpeedLimitSource.map],
    }
    self.source = SpeedLimitSource.none
    for source in ALL_SOURCES:
      self._reset_limit_sources(source)

    self.is_metric = self.params.get_bool("IsMetric")
    self.offset_type = get_sanitize_int_param(
      "SpeedLimitOffsetType",
      OffsetType.min().value,
      OffsetType.max().value,
      self.params
    )
    self.offset_value = self.params.get("SpeedLimitValueOffset", return_default=True)
    self.assist_max_speed = self._get_assist_max_speed()
    self.predictive = self._get_predictive()
    self.ahead = SpeedLimitAhead()
    self._map_mono_time = 0
    self._map_age = float('inf')  # s since the map knew the position
    # a higher limit after an announced lower one that didn't come has to be confirmed: maybe the map is wrong
    self.confirm_raise = False
    self._announced = 0.
    self._raise_seen = False
    self.coming_asks = True  # Speed Limit Assist would ask about the map's next limit
    self.confirm_drop = False  # a large step down has to be confirmed as well
    self._map_limit = 0.  # the last plausible one

    self.v_ego = 0.
    self.speed_limit = 0.
    self.speed_limit_last = 0.
    self.speed_limit_final = 0.
    self.speed_limit_final_last = 0.
    self.speed_limit_offset = 0.

  def update_speed_limit_states(self) -> None:
    self.speed_limit_final = min(self.speed_limit + self.speed_limit_offset, self.assist_max_speed)

    if self.speed_limit > 0.:
      self.speed_limit_last = self.speed_limit
      self.speed_limit_final_last = self.speed_limit_final

  @property
  def speed_limit_valid(self) -> bool:
    return self.speed_limit > 0.

  @property
  def speed_limit_last_valid(self) -> bool:
    return self.speed_limit_last > 0.

  @property
  def map_known(self) -> bool:
    """Without GPS the map goes on with the last position, maybe the one from the last drive"""
    return self._map_age <= LIMIT_MAX_MAP_DATA_AGE

  def _update_confirm_raise(self) -> None:
    if self._raise_seen:  # Speed Limit Assist has asked
      self._announced = 0.
    self._announced = self.ahead.ended or self._announced
    # the camera's limit can hide the map's for a while, or the map knows none
    self._raise_seen = self._announced > 0. and self.source == SpeedLimitSource.map and self.speed_limit > 0.
    self.confirm_raise = self._raise_seen and self.speed_limit > self._announced + 0.3

  @property
  def force_confirm(self) -> bool:
    return self.confirm_raise or self.confirm_drop

  def plausible(self, limit: float) -> bool:
    """Limits go down in steps. The map can have the limit of the road next to or below this one"""
    return drop_kph(self._map_limit, limit) < IMPLAUSIBLE_DROP or (self.v_ego - limit) * CV.MS_TO_KPH <= TOO_FAST

  def _plausible_map_limits(self, current: float, next_limit: float) -> tuple[float, float]:
    """An implausible one counts as unknown until the car is slow enough for it"""
    if current > 0. and not self.plausible(current):
      current = 0.
    self._map_limit = current or self._map_limit
    if next_limit > 0. and next_limit != self.ahead.limit and not self.plausible(next_limit):
      next_limit = 0.
    return current, next_limit

  def update_params(self):
    if self.frame % int(PARAMS_UPDATE_PERIOD / DT_MDL) == 0:
      self.policy = self.params.get("SpeedLimitPolicy", return_default=True)
      self.is_metric = self.params.get_bool("IsMetric")
      self.offset_type = self.params.get("SpeedLimitOffsetType", return_default=True)
      self.offset_value = self.params.get("SpeedLimitValueOffset", return_default=True)
      self.assist_max_speed = self._get_assist_max_speed()
      self.predictive = self._get_predictive()

  def _get_predictive(self) -> bool:
    return self.params.get("SpeedLimitMode", return_default=True) == Mode.assist and self.params.get_bool("SpeedLimitAssistPredictive")

  def _get_assist_max_speed(self) -> float:
    # the highest set speed Speed Limit Assist asks for, in m/s. The driver can still set a higher one
    if self.params.get("SpeedLimitMode", return_default=True) != Mode.assist or not self.params.get_bool("SpeedLimitAssistMaxSpeedEnabled"):
      return float('inf')
    return float(self.params.get("SpeedLimitAssistMaxSpeed", return_default=True) * (CV.KPH_TO_MS if self.is_metric else CV.MPH_TO_MS))

  def _get_speed_limit_offset(self, speed_limit: float | None = None) -> float:
    speed_limit = self.speed_limit if speed_limit is None else speed_limit
    if self.offset_type == OffsetType.off:
      return 0
    elif self.offset_type == OffsetType.fixed:
      return float(self.offset_value * (CV.KPH_TO_MS if self.is_metric else CV.MPH_TO_MS))
    elif self.offset_type == OffsetType.percentage:
      return float(self.offset_value * 0.01 * speed_limit)
    else:
      raise NotImplementedError("Offset not supported")

  def _reset_limit_sources(self, source: custom.LongitudinalPlanSP.SpeedLimit.Source) -> None:
    self.limit_solutions[source] = 0.
    self.distance_solutions[source] = 0.

  def _get_from_car_state(self, sm: messaging.SubMaster, camera_limit: float = 0.) -> None:
    self._reset_limit_sources(SpeedLimitSource.car)
    self.limit_solutions[SpeedLimitSource.car] = camera_limit or sm['carStateSP'].speedLimit
    self.distance_solutions[SpeedLimitSource.car] = 0.

  def _get_from_map_data(self, sm: messaging.SubMaster) -> None:
    self._reset_limit_sources(SpeedLimitSource.map)
    if self.predictive:
      self._process_map_data_predictive(sm)
    else:
      self._map_age = 0.  # _process_map_data has its own check
      self.ahead.reset()
      self._process_map_data(sm)

  def _process_map_data_predictive(self, sm: messaging.SubMaster) -> None:
    map_data = sm['liveMapDataSP']
    mono_time = sm.logMonoTime['liveMapDataSP']
    map_updated = mono_time != self._map_mono_time
    self._map_mono_time = mono_time
    self._map_age = 0. if sm.valid['liveMapDataSP'] and sm.alive['liveMapDataSP'] else self._map_age + DT_MDL
    if not self.map_known:
      self.ahead.reset()
      return

    current = map_data.speedLimit if map_data.speedLimitValid else 0.
    next_limit = map_data.speedLimitAhead if map_data.speedLimitAheadValid else 0.
    current, next_limit = self._plausible_map_limits(current, next_limit)
    self.coming_asks = self._needs_confirmation(sm['carState'].vCruiseCluster, next_limit)
    limit, distance = self.ahead.update(self.v_ego, current, next_limit, map_data.speedLimitAheadDistance, map_updated,
                                        self.get_target_speed, sm['selfdriveState'].personality, self.coming_asks)
    self.limit_solutions[SpeedLimitSource.map] = limit
    self.distance_solutions[SpeedLimitSource.map] = distance

  def _needs_confirmation(self, v_cruise_cluster_kph: float, next_limit: float) -> bool:
    # as Speed Limit Assist decides: only a set speed that follows the limit changes by itself, and only at/above the threshold
    conv = CV.MS_TO_KPH if self.is_metric else CV.MS_TO_MPH
    set_speed = round(v_cruise_cluster_kph * CV.KPH_TO_MS * conv)
    threshold = CONFIRM_SPEED_THRESHOLD[self.is_metric]
    follows = set_speed == round(self.speed_limit_final_last * conv)
    return not follows or set_speed < threshold or round(self.get_target_speed(next_limit) * conv) < threshold or \
      drop_kph(self.speed_limit_last, next_limit) >= CONFIRM_DROP

  def get_target_speed(self, speed_limit: float) -> float:
    return min(speed_limit + self._get_speed_limit_offset(speed_limit), self.assist_max_speed)

  def _process_map_data(self, sm: messaging.SubMaster) -> None:
    gps_data = sm[self._gps_location_service]
    map_data = sm['liveMapDataSP']

    gps_fix_age = time.monotonic() - gps_data.unixTimestampMillis * 1e-3
    if gps_fix_age > LIMIT_MAX_MAP_DATA_AGE:
      return

    speed_limit = map_data.speedLimit if map_data.speedLimitValid else 0.
    next_speed_limit = map_data.speedLimitAhead if map_data.speedLimitAheadValid else 0.

    self._calculate_map_data_limits(sm, *self._plausible_map_limits(speed_limit, next_speed_limit))

  def _calculate_map_data_limits(self, sm: messaging.SubMaster, speed_limit: float, next_speed_limit: float) -> None:
    gps_data = sm[self._gps_location_service]
    map_data = sm['liveMapDataSP']

    distance_since_fix = self.v_ego * (time.monotonic() - gps_data.unixTimestampMillis * 1e-3)
    distance_to_speed_limit_ahead = max(0., map_data.speedLimitAheadDistance - distance_since_fix)

    self.limit_solutions[SpeedLimitSource.map] = speed_limit
    self.distance_solutions[SpeedLimitSource.map] = 0.

    # FIXME-SP: this is not working as expected
    if 0. < next_speed_limit < self.v_ego:
      adapt_time = (next_speed_limit - self.v_ego) / LIMIT_ADAPT_ACC
      adapt_distance = self.v_ego * adapt_time + 0.5 * LIMIT_ADAPT_ACC * adapt_time ** 2

      if distance_to_speed_limit_ahead <= adapt_distance:
        self.limit_solutions[SpeedLimitSource.map] = next_speed_limit
        self.distance_solutions[SpeedLimitSource.map] = distance_to_speed_limit_ahead

  def _get_source_solution_according_to_policy(self) -> custom.LongitudinalPlanSP.SpeedLimit.Source:
    sources_for_policy = self._policy_to_sources_map[Policy(self.policy)]

    if Policy(self.policy) != Policy.combined:
      # They are ordered in the order of preference, so we pick the first that's non-zero
      for source in sources_for_policy:
        if self.limit_solutions[source] > 0.:
          return source
      return SpeedLimitSource.none

    sources_with_limits = [(s, limit) for s, limit in [(s, self.limit_solutions[s]) for s in sources_for_policy] if limit > 0.]
    if sources_with_limits:
      return min(sources_with_limits, key=lambda x: x[1])[0]

    return SpeedLimitSource.none

  def _resolve_limit_sources(self, sm: messaging.SubMaster, camera=None, sla=None) -> tuple[float, float, custom.LongitudinalPlanSP.SpeedLimit.Source]:
    """Get limit solutions from each data source"""
    self._get_from_car_state(sm, camera.limit if camera else 0.)
    self._get_from_map_data(sm)

    source = self._get_source_solution_according_to_policy()
    if camera and camera.offer and source != SpeedLimitSource.car:
      camera.not_chosen(self, sla)
      self._get_from_car_state(sm, camera.limit)
      source = self._get_source_solution_according_to_policy()
    speed_limit = self.limit_solutions[source] if source else 0.
    distance = self.distance_solutions[source] if source else 0.

    return speed_limit, distance, source

  def update(self, v_ego: float, sm: messaging.SubMaster, camera=None, sla=None) -> None:
    """camera: Traffic Sign Recognition's CameraLimit"""
    self.v_ego = v_ego
    self.update_params()

    if camera:
      camera.update(sm, self, sla)
    self.speed_limit, self.distance, self.source = self._resolve_limit_sources(sm, camera, sla)
    self.speed_limit_offset = self._get_speed_limit_offset()

    self.confirm_drop = self.speed_limit > 0. and drop_kph(self.speed_limit_last, self.speed_limit) >= CONFIRM_DROP
    self.update_speed_limit_states()
    self._update_confirm_raise()

    self.frame += 1

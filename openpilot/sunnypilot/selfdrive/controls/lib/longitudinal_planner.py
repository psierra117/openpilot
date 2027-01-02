"""
Copyright (c) 2021-, Haibin Wen, sunnypilot, and a number of other contributors.

This file is part of sunnypilot and is licensed under the MIT License.
See the LICENSE.md file in the root directory for more details.
"""

from openpilot.cereal import messaging, custom
from opendbc.car import structs
from openpilot.common.constants import CV
from openpilot.selfdrive.car.cruise import V_CRUISE_MAX
from openpilot.selfdrive.controls.lib.curve_speed import CurveSpeed
from openpilot.sunnypilot.junctions.slow_down import DECEL, MAX_START_M, REACTION_S, JunctionPlanner
from openpilot.sunnypilot.selfdrive.car.mqb import gateway_missing
from openpilot.sunnypilot.selfdrive.controls.lib.curve_brake import CurveBrake
from openpilot.sunnypilot.selfdrive.controls.lib.e2e_alerts_helper import E2EAlertsHelper
from openpilot.sunnypilot.selfdrive.controls.lib.firm_brake import FirmBrake
from openpilot.sunnypilot.selfdrive.controls.lib.hypermiling import Hypermiling, LimitAhead, SlowAhead
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.map_controller import TARGET_OFFSET
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.smart_cruise_control import SmartCruiseControl
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.camera_limit import CameraLimit
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.early_limit import EarlyLimit
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.limit_pace import LimitPace
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_ahead import SpeedLimitBrake, personality_index
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import CRUISE_BUTTONS_MINUS, CRUISE_BUTTONS_PLUS, ButtonType, SpeedLimitAssist
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_resolver import SpeedLimitResolver
from openpilot.sunnypilot.selfdrive.controls.lib.stop_hold import StopHold
from openpilot.sunnypilot.selfdrive.controls.lib.worth_it import CURVE_DECEL, Slow, limit_ahead
from openpilot.sunnypilot.selfdrive.selfdrived.events import EventsSP
from openpilot.sunnypilot.models.helpers import get_active_bundle

LongitudinalPlanSource = custom.LongitudinalPlanSP.LongitudinalPlanSource
AssistState = custom.LongitudinalPlanSP.SpeedLimit.AssistState
EventNameSP = custom.OnroadEventSP.EventName


class NoCurveSpeed:
  def reset(self):
    pass

  def update(self, model, roll) -> float:
    return 0.0


class LongitudinalPlannerSP:
  dt: float

  def __init__(self, CP: structs.CarParams, CP_SP: structs.CarParamsSP, mpc):
    self.events_sp = EventsSP()
    self.resolver = SpeedLimitResolver()
    self.scc = SmartCruiseControl()
    self.resolver = SpeedLimitResolver()
    self.sla = SpeedLimitAssist(CP, CP_SP)
    self.camera_limit = CameraLimit(supported=not self.sla.pcm_op_long)
    self.speed_limit_brake = SpeedLimitBrake()
    self.speed_limit_a_min = 0.
    self.early_limit = EarlyLimit()
    self.limit_pace = LimitPace()
    self.firm_brake = FirmBrake()
    self.curve_brake = CurveBrake()
    self.junctions = JunctionPlanner()
    self.hypermiling = Hypermiling(CP, CP_SP)
    self.driver_goes_on = False  # + or RESUME, but not to take a speed limit
    self.generation = int(model_bundle.generation) if (model_bundle := get_active_bundle()) else None
    self.source = LongitudinalPlanSource.cruise
    self.e2e_alerts_helper = E2EAlertsHelper()
    self.openpilot_longitudinal = CP.openpilotLongitudinalControl
    self.gateway_missing = gateway_missing(CP) and CP_SP.pcmCruiseSpeed  # not with Intelligent Cruise Button Management

    self.output_v_target = 0.
    self.output_a_target = 0.
    self.stop_hold = StopHold()

  # LongitudinalPlanner assigns this every frame: a release shorter than the debounce keeps the stop
  @property
  def output_should_stop(self) -> bool:
    return self.stop_hold.should_stop

  @output_should_stop.setter
  def output_should_stop(self, should_stop: bool) -> None:
    self.stop_hold.update(should_stop)

  def update_targets(self, sm: messaging.SubMaster, v_ego: float, a_ego: float, v_cruise: float) -> tuple[float, float]:
    CS = sm['carState']
    v_cruise_cluster_kph = min(CS.vCruiseCluster, V_CRUISE_MAX)
    v_cruise_cluster = v_cruise_cluster_kph * CV.KPH_TO_MS

    long_enabled = sm['carControl'].enabled
    long_override = sm['carControl'].cruiseControl.override

    # Smart Cruise Control
    self.scc.update(sm, long_enabled and not self.gateway_missing, long_override, v_ego, a_ego, v_cruise)

    released = self.sla.take_released()
    asks = self.sla.state == AssistState.preActive or self.early_limit.offered > 0.
    self.driver_goes_on = bool((released >> ButtonType.accelCruise) & 1 or ((released >> ButtonType.resumeCruise) & 1 and not asks))
    self.early_limit.update(self.resolver, self.sla, bool((released >> ButtonType.resumeCruise) & 1))

    # Speed Limit Resolver
    self.resolver.update(v_ego, sm, self.camera_limit, self.sla)
    self.camera_limit.hand_over(sm, self.resolver, self.sla)

    # Speed Limit Assist
    taken_early = self.early_limit.takes_over(self.resolver)
    has_speed_limit = self.resolver.speed_limit_valid or self.resolver.speed_limit_last_valid
    self.sla.update(long_enabled, long_override, v_ego, a_ego, v_cruise_cluster, self.resolver.speed_limit,
                    self.resolver.speed_limit_final_last, has_speed_limit, self.resolver.distance, self.events_sp,
                    self.camera_limit.force_confirm or self.resolver.force_confirm, taken_early)
    if taken_early:
      self.early_limit.done()
    self._update_pace(CS, a_ego, long_enabled, long_override)

    targets = {
      LongitudinalPlanSource.cruise: (v_cruise, a_ego),
      LongitudinalPlanSource.sccVision: (self.scc.vision.output_v_target, self.scc.vision.output_a_target),
      LongitudinalPlanSource.sccMap: (self.scc.map.output_v_target, self.scc.map.output_a_target),
      LongitudinalPlanSource.speedLimitAssist: (self.sla.output_v_target, self.sla.output_a_target),
    }

    self.source = min(targets, key=lambda k: targets[k][0])
    self.output_v_target, self.output_a_target = targets[self.source]

    a_min = self.speed_limit_brake.update(self.resolver.predictive, long_enabled, self.sla.is_active, long_override, v_ego,
                                          self.resolver.speed_limit_final_last, self.resolver.distance, sm['selfdriveState'].personality, taken_early)
    firm = self.firm_brake.update(long_enabled and self.sla.resume_confirms, long_override, v_ego, v_cruise_cluster,
                                  any((released >> b) & 1 for b in CRUISE_BUTTONS_PLUS), any((released >> b) & 1 for b in CRUISE_BUTTONS_MINUS),
                                  sm['selfdriveState'].personality)
    curve = self.curve_brake.update(self.scc.vision, self.scc.map, v_ego)
    if self.source not in (LongitudinalPlanSource.sccVision, LongitudinalPlanSource.sccMap):  # a lower set speed or limit
      curve = 0.
    # the first two end at the set speed or limit. Until then they also count while Smart Cruise Control slows the car for a curve
    self.speed_limit_a_min = min(a_min, firm, curve)
    return self.output_v_target, self.output_a_target

  def slows_ahead(self, sm: messaging.SubMaster) -> list[Slow]:
    """Where the map says that the car will have to slow down"""
    personality = personality_index(sm['selfdriveState'].personality)
    slows = [Slow(t.speed, t.distance, DECEL[personality]) for t in self.junctions.ahead]
    if self.scc.map.enabled and sm[self.scc.map.gps_location_service].hasFix:  # otherwise the distances don't get shorter
      slows += [Slow(speed, distance, CURVE_DECEL) for speed, distance in self.scc.map.ahead]
    if self.sla.is_enabled:
      ahead = self.resolver.ahead
      limit, distance = ahead.coming
      if limit <= 0. and self.sla.state == AssistState.preActive:  # the driver is being asked
        limit, distance = ahead.lower_limit, ahead.remaining
      if limit > 0.:
        slows.append(limit_ahead(self.resolver.get_target_speed(limit), distance, personality))
    return slows

  def gps_slope(self, sm: messaging.SubMaster) -> float | None:
    """How steep the road is, from how fast GPS says the car climbs"""
    service = self.scc.map.gps_location_service
    gps = sm[service]
    if not sm.alive[service] or not gps.hasFix or len(gps.vNED) != 3 or gps.speed < 5.:
      return None
    return -gps.vNED[2] / gps.speed

  def rolls_to(self) -> LimitAhead | None:
    """For "Hypermiling in E": the map's lower limit that the car slows down to, or the next one if it's going to count without a question"""
    ahead = self.resolver.ahead
    if ahead.lower_limit > 0.:
      if not self.sla.is_active or self.resolver.speed_limit != ahead.limit:  # the camera's can be the lower one
        return None
      return LimitAhead(self.resolver.get_target_speed(ahead.limit), ahead.remaining, True)
    limit, distance = ahead.coming
    if limit <= 0. or ahead.is_higher(limit) or not self.sla.is_enabled:
      return None
    if self.early_limit.accepted <= 0. and (not self.sla.is_active or self.resolver.coming_asks):
      return None
    return LimitAhead(self.resolver.get_target_speed(limit), distance, False)

  def rolls_before(self, sm: messaging.SubMaster, v_ego: float) -> list[SlowAhead]:
    """For "Hypermiling in E": the curves and junctions ahead and where the braking for them starts"""
    decel = DECEL[personality_index(sm['selfdriveState'].personality)]
    slows = [SlowAhead(t.speed, t.distance, min((v_ego ** 2 - t.speed ** 2) / (2. * decel) + REACTION_S * v_ego, MAX_START_M))
             for t in self.junctions.ahead]
    if self.scc.map.enabled and sm[self.scc.map.gps_location_service].hasFix:
      slows += [SlowAhead(speed, distance, (v_ego ** 2 - speed ** 2) / (2. * CURVE_DECEL) + speed * TARGET_OFFSET)
                for speed, distance in self.scc.map.ahead]
    if self.scc.vision.is_active:  # it's here already: no rolling instead of braking
      slows.append(SlowAhead(self.scc.vision.output_v_target, 0., float('-inf')))
    return slows

  def _update_pace(self, CS, a_target: float, long_enabled: bool, long_override: bool) -> None:
    target, distance = 0., 0.
    if self.early_limit.accepted > 0.:
      target, distance = self.resolver.get_target_speed(self.early_limit.accepted), self.resolver.ahead.coming[1]
      if distance <= 0.:  # the map lost it, maybe only for a moment
        return
    elif long_enabled and self.sla.is_active:
      target, distance = self.resolver.speed_limit_final_last, self.resolver.distance
    driver_acts = long_override or CS.brakePressed or CS.gasPressed or self.firm_brake.active
    accel = CS.aEgo if CS.gasPressed else a_target
    if self.limit_pace.update(CS.vEgo, target, distance, driver_acts, accel, self.early_limit.accepted > 0.):
      self.events_sp.add(EventNameSP.speedLimitTooFast)

  def _update_curve_speed(self) -> None:
    # with Smart Cruise Control vision on, curve slowdown is its job, not upstream's e2e curve offset
    scc_curves = self.scc.vision.enabled and self.openpilot_longitudinal
    if scc_curves != isinstance(self.curve_speed, NoCurveSpeed):
      self.curve_speed = NoCurveSpeed() if scc_curves else CurveSpeed(self.dt)

  def update(self, sm: messaging.SubMaster) -> None:
    self._update_curve_speed()

    self.events_sp.clear()
    self.e2e_alerts_helper.update(sm, self.events_sp)

  def publish_longitudinal_plan_sp(self, sm: messaging.SubMaster, pm: messaging.PubMaster) -> None:
    plan_sp_send = messaging.new_message('longitudinalPlanSP')

    plan_sp_send.valid = sm.all_checks(service_list=['carState', 'controlsState'])

    longitudinalPlanSP = plan_sp_send.longitudinalPlanSP
    longitudinalPlanSP.longitudinalPlanSource = self.source
    longitudinalPlanSP.vTarget = float(self.output_v_target)
    longitudinalPlanSP.aTarget = float(self.output_a_target)
    longitudinalPlanSP.events = self.events_sp.to_msg()

    # Smart Cruise Control
    smartCruiseControl = longitudinalPlanSP.smartCruiseControl
    # Vision Control
    sccVision = smartCruiseControl.vision
    sccVision.state = self.scc.vision.state
    sccVision.vTarget = float(self.scc.vision.output_v_target)
    sccVision.aTarget = float(self.scc.vision.output_a_target)
    sccVision.currentLateralAccel = float(self.scc.vision.current_lat_acc)
    sccVision.maxPredictedLateralAccel = float(self.scc.vision.max_pred_lat_acc)
    sccVision.enabled = self.scc.vision.is_enabled
    sccVision.active = self.scc.vision.is_active
    # Map Control
    sccMap = smartCruiseControl.map
    sccMap.state = self.scc.map.state
    sccMap.vTarget = float(self.scc.map.output_v_target)
    sccMap.aTarget = float(self.scc.map.output_a_target)
    sccMap.enabled = self.scc.map.is_enabled
    sccMap.active = self.scc.map.is_active

    # Speed Limit
    speedLimit = longitudinalPlanSP.speedLimit
    resolver = speedLimit.resolver
    resolver.speedLimit = float(self.resolver.speed_limit)
    resolver.speedLimitLast = float(self.resolver.speed_limit_last)
    resolver.speedLimitFinal = float(self.resolver.speed_limit_final)
    resolver.speedLimitFinalLast = float(self.resolver.speed_limit_final_last)
    resolver.speedLimitValid = self.resolver.speed_limit_valid
    resolver.speedLimitLastValid = self.resolver.speed_limit_last_valid
    resolver.speedLimitOffset = float(self.resolver.speed_limit_offset)
    resolver.distToSpeedLimit = float(self.resolver.distance)
    resolver.source = self.resolver.source
    assist = speedLimit.assist
    assist.state = self.sla.state
    assist.enabled = self.sla.is_enabled
    assist.active = self.sla.is_active
    assist.vTarget = float(self.sla.output_v_target)
    assist.aTarget = float(self.sla.output_a_target)
    assist.early = self.early_limit.state
    assist.earlyLimit = float(self.early_limit.limit)
    assist.pace = self.limit_pace.pace
    self.camera_limit.publish(speedLimit.camera, self.resolver, self.sla)

    self.junctions.publish(longitudinalPlanSP.junction)
    longitudinalPlanSP.hypermiling = self.hypermiling.active

    # E2E Alerts
    e2eAlerts = longitudinalPlanSP.e2eAlerts
    e2eAlerts.greenLightAlert = self.e2e_alerts_helper.green_light_alert
    e2eAlerts.leadDepartAlert = self.e2e_alerts_helper.lead_depart_alert

    pm.send('longitudinalPlanSP', plan_sp_send)

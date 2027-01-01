import math
from types import SimpleNamespace as NS

import pytest

from openpilot.common.realtime import DT_MDL
from openpilot.selfdrive.controls.lib.longitudinal_planner import A_CRUISE_MIN, get_cruise_accel
from openpilot.sunnypilot.selfdrive.controls.lib.curve_brake import CurveBrake
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control import map_controller
from openpilot.sunnypilot.selfdrive.controls.lib.smart_cruise_control.map_controller import SmartCruiseControlMap

PER_M = 1 / (map_controller.R * map_controller.TO_RADIANS)  # degrees of latitude


def vision(over=None, v=25.):
  return NS(is_active=over is not None, v_target=v - (over or 0.) / 3.6)


def approach(monkeypatch, kph, curve_kph, firm=True, set_kph=None):
  """A straight road to the north with a curve after 600 m, the real map part. Returns the speed there, the hardest braking and where it began"""
  target = {"latitude": 600 * PER_M, "longitude": 0.001 * PER_M, "velocity": curve_kph / 3.6}
  points = [{"latitude": m * PER_M, "longitude": 0.001 * PER_M, "velocity": 70.} for m in range(0, 600, 20)] + [target]
  monkeypatch.setattr(map_controller, "velocities_from_param", lambda *a: points)
  scc, brake = SmartCruiseControlMap(), CurveBrake()
  scc.enabled, scc.update_params = True, lambda: None
  x, v, a, cmd, hardest, began, cruise = 0., kph / 3.6, 0., 0., 0., None, (set_kph or kph) / 3.6
  while x < 600:
    sm = {scc.gps_location_service: NS(latitude=x * PER_M, longitude=0.)}
    scc.update(sm, True, False, v, cmd, cruise)  # ty: ignore[invalid-argument-type]
    a_min = brake.update(vision(), scc, v) if firm else 0.
    previous = cmd
    cmd = get_cruise_accel(min(cruise, scc.output_v_target), v, cmd, previous, DT_MDL, min(A_CRUISE_MIN, a_min))
    a += (cmd - a) * DT_MDL / 0.4
    v += a * DT_MDL
    x += v * DT_MDL
    hardest = min(hardest, a)
    if began is None and a < -0.3:
      began = 600 - x
  return v * 3.6, hardest, began


@pytest.mark.parametrize("kph,curve", [(100, 69), (100, 45), (80, 40), (65, 35)])
def test_reaches_the_curve_at_its_speed(monkeypatch, kph, curve):
  before, _, _ = approach(monkeypatch, kph, curve, firm=False)
  v, hardest, _ = approach(monkeypatch, kph, curve)
  assert before > curve + 7 and v < curve + 3 and -1.55 < hardest < -0.9


def test_slow_roads_are_unchanged(monkeypatch):
  assert approach(monkeypatch, 45, 30) == approach(monkeypatch, 45, 30, firm=False)


def test_not_firmer_than_1_5_when_its_late():
  brake = CurveBrake()
  late = NS(is_active=True, output_v_target=10., target_lat=30 * PER_M, target_lon=0.001 * PER_M, last_position=NS(latitude=0., longitude=0.))
  assert brake.update(vision(), late, 28.) == -1.5
  assert brake.update(vision(), late, 11.) < -0.5  # it goes on below 50 km/h
  late.is_active = False
  assert brake.update(vision(), late, 11.) == 0.


def test_the_cameras_curve():
  off = NS(is_active=False, target_lat=0., target_lon=0.)
  for over, expected in ((3, 0.), (15, -1.), (25, -1.5), (40, -1.5)):
    assert math.isclose(CurveBrake().update(vision(over), off, 25.), expected, abs_tol=0.01)
  assert CurveBrake().update(vision(20, 12.), off, 12.) == 0.  # slow
  brake = CurveBrake()
  assert brake.update(vision(20), off, 25.) < -1. and brake.update(vision(), off, 25.) == 0.


def test_a_map_target_without_a_place():
  assert CurveBrake().update(vision(), NS(is_active=True, output_v_target=10., target_lat=0., target_lon=0.), 28.) == 0.

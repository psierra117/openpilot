import pytest

from opendbc.car import structs
from opendbc.car.structs import car
from opendbc.car.volkswagen.interface import CarInterface
from opendbc.car.volkswagen.values import CAR
from openpilot.cereal import custom
from openpilot.common.params import Params
from openpilot.sunnypilot.selfdrive.car.interfaces import _cleanup_unsupported_params
from openpilot.sunnypilot.selfdrive.car.mqb import gateway_missing
from openpilot.sunnypilot.selfdrive.controls.lib.longitudinal_planner import LongitudinalPlannerSP
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.common import Mode
from openpilot.sunnypilot.selfdrive.controls.lib.speed_limit.speed_limit_assist import SpeedLimitAssist

KEPT = ("AlphaLongitudinalEnabled", "CustomAccIncrementsEnabled", "SmartCruiseControlVision", "SmartCruiseControlMap")
GATEWAY_BUS_1 = {0x40: 8, 0x86: 8, 0xB2: 8, 0xFD: 8}


def get_cp(bus_1, alpha_long=True, candidate=CAR.SKODA_OCTAVIA_MK3):
  fingerprint = {i: {} for i in range(8)}
  fingerprint[1] = dict(bus_1)
  return CarInterface.get_params(candidate, fingerprint, [], alpha_long, False, docs=False)


def get_cp_sp():
  CP_SP = custom.CarParamsSP.new_message()
  CP_SP.pcmCruiseSpeed = True
  return CP_SP


@pytest.fixture
def params():
  params = Params()
  for key in KEPT:
    params.put_bool(key, True, block=True)
  params.put("SpeedLimitMode", int(Mode.assist), block=True)
  return params


def test_gateway_recognized():
  CP = get_cp(GATEWAY_BUS_1)
  assert not gateway_missing(CP)
  assert CP.alphaLongitudinalAvailable and CP.openpilotLongitudinalControl and not CP.pcmCruise
  assert CP.safetyConfigs[-1].safetyParam == 1


def test_no_openpilot_longitudinal_without_gateway():
  # the kept setting must not turn it on
  CP = get_cp({})
  assert gateway_missing(CP)
  assert not CP.alphaLongitudinalAvailable and not CP.openpilotLongitudinalControl and CP.pcmCruise
  assert CP.safetyConfigs[-1].safetyParam == 0


def test_settings_kept_without_gateway(params):
  CP, CP_SP = get_cp({}), get_cp_sp()
  _cleanup_unsupported_params(CP, CP_SP, params)
  sla = SpeedLimitAssist(CP, CP_SP)
  assert not sla.enabled  # kept, but without effect
  sla.update_params()
  assert not sla.enabled
  assert all(params.get_bool(key) for key in KEPT)
  assert params.get("SpeedLimitMode") == Mode.assist
  # next good start
  assert SpeedLimitAssist(get_cp(GATEWAY_BUS_1), CP_SP).enabled


def test_settings_cleared_when_turned_off(params):
  # gateway recognized, Alpha Longitudinal off: as in sunnypilot
  _cleanup_unsupported_params(get_cp(GATEWAY_BUS_1, alpha_long=False), get_cp_sp(), params)
  assert not any(params.get_bool(key) for key in KEPT[1:])
  assert params.get("SpeedLimitMode") == Mode.warning


def test_other_brands_and_meb():
  CP = get_cp({})
  CP.brand = "toyota"
  assert not gateway_missing(CP)
  assert not gateway_missing(get_cp({}, candidate=CAR.VOLKSWAGEN_ID4_MK1))


@pytest.mark.parametrize("pcm_cruise_speed,switched_off", [(True, True), (False, False)])
def test_smart_cruise_control_with_button_management(pcm_cruise_speed, switched_off):
  """Intelligent Cruise Button Management applies its speed without openpilot longitudinal"""
  CP = car.CarParams(brand="volkswagen", networkLocation=car.CarParams.NetworkLocation.fwdCamera)
  planner = LongitudinalPlannerSP(CP, structs.CarParamsSP(pcmCruiseSpeed=pcm_cruise_speed), None)
  assert planner.gateway_missing == switched_off

from opendbc.car.structs import car
from opendbc.car.volkswagen.values import VolkswagenFlags

OTHER_PLATFORMS = VolkswagenFlags.PQ | VolkswagenFlags.MLB | VolkswagenFlags.MEB | VolkswagenFlags.MEB_GEN2


def is_mqb(brand: str, flags: int) -> bool:
  """Volkswagen Group cars on the MQB platform. It has no flag of its own, the others do"""
  return brand == "volkswagen" and not flags & OTHER_PLATFORMS


def is_pq(brand: str, flags: int) -> bool:
  return brand == "volkswagen" and bool(flags & VolkswagenFlags.PQ)


def gateway_missing(CP) -> bool:
  """
  The gateway harness wasn't recognized: a camera harness, or a gateway harness with a bad contact at startup.
  openpilot longitudinal is not available then, but its settings are kept for the next good start.
  """
  return CP.brand == "volkswagen" and not CP.flags & VolkswagenFlags.MEB and CP.networkLocation != car.CarParams.NetworkLocation.gateway

from enum import IntFlag


class VolkswagenFlagsSP(IntFlag):
  ECO_COASTING = 1  # MQB: the gearbox may coast in E with cruise on
  BRAKE_PROMPT = 2  # MQB: the cluster asks for the brake behind a standing car
  HYPERMILING = 4  # MQB: drive for low consumption in E, see hypermiling.py
  COAST_PAUSE = 8  # MQB: cruise is only on standby while the car may coast, needs ECO_COASTING

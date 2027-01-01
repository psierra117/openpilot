#!/usr/bin/env python3

import time
from collections.abc import Callable
from multiprocessing import Process

from openpilot.common.params import Params
from openpilot.system.manager.process import launcher
from openpilot.common.swaglog import cloudlog
from openpilot.common.hardware import HARDWARE
from openpilot.common.version import get_build_metadata
from openpilot.sunnypilot.local_connect import comma_connect_chosen

ATHENA_MGR_PID_PARAM = "AthenadPid"
CHECK_ENABLED_S = 5


def main():
  manage_athenad("DongleId", ATHENA_MGR_PID_PARAM, 'athenad', 'openpilot.system.athena.athenad', is_enabled=comma_connect_chosen)


def manage_athenad(dongle_id_param, pid_param, process_name, target, is_enabled: Callable[[Params], bool] | None = None):
  params = Params()

  def enabled() -> bool:
    return is_enabled is None or is_enabled(params)

  dongle_id = params.get(dongle_id_param)
  build_metadata = get_build_metadata()

  cloudlog.bind_global(dongle_id=dongle_id,
                       version=build_metadata.openpilot.version,
                       origin=build_metadata.openpilot.git_normalized_origin,
                       branch=build_metadata.channel,
                       commit=build_metadata.openpilot.git_commit,
                       dirty=build_metadata.openpilot.is_dirty,
                       device=HARDWARE.get_device_type())

  try:
    while 1:
      if not enabled():
        time.sleep(CHECK_ENABLED_S)
        continue

      cloudlog.info(f"starting {process_name} daemon")
      proc = Process(name=process_name, target=launcher, args=(target, process_name))
      proc.start()
      while proc.is_alive():
        proc.join(CHECK_ENABLED_S)
        if proc.is_alive() and not enabled():
          cloudlog.info(f"stopping {process_name} daemon, turned off")
          proc.kill()  # its sessions die with it
          proc.join()
          params.remove("LastAthenaPingTime")
      cloudlog.event(f"{process_name} exited", exitcode=proc.exitcode)
      time.sleep(5)
  except Exception:
    cloudlog.exception(f"manage_{process_name}.exception")
  finally:
    params.remove(pid_param)

if __name__ == '__main__':
  main()

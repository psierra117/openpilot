#!/usr/bin/env python3
"""Compiles the networks for the GPU while the car is off, again after new model files or an update"""
import multiprocessing
import time

from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.tsr import models_present
from openpilot.sunnypilot.tsr.networks import compile_networks, fingerprint, is_compiled
from openpilot.sunnypilot.tsr.sign_log import SignLog

INTERVAL = 10.  # s


def compile_child(error) -> None:
  try:
    times = compile_networks()
    SignLog().message("GPU while parked: " + ", ".join(f"{name} {ms:.1f} ms" for name, ms in times.items()))
  except Exception as e:
    cloudlog.exception("tsr: compiling failed")
    error.put(f"{type(e).__name__}: {e}")


def step(failed: set, log: SignLog, spawn) -> None:
  if not models_present() or is_compiled():
    return
  key = fingerprint()
  if key in failed:
    return
  log.message("compiling the networks for the GPU, this takes a few minutes")
  start = time.monotonic()
  error = spawn.Queue()
  child = spawn.Process(target=compile_child, args=(error,), daemon=True)  # its GPU memory is free again afterwards
  child.start()
  child.join()
  if is_compiled():
    log.message(f"networks compiled in {time.monotonic() - start:.0f} s, TSR is ready")
  else:
    failed.add(key)
    reason = error.get(timeout=1.) if child.exitcode == 0 else f"exit code {child.exitcode}"
    log.message(f"compiling failed, TSR disabled: {reason}")


def main() -> None:
  failed: set[str] = set()
  log, spawn = SignLog(), multiprocessing.get_context("spawn")
  while True:
    try:
      step(failed, log, spawn)
    except Exception:
      cloudlog.exception("tsr: compile process")
    time.sleep(INTERVAL)


if __name__ == "__main__":
  main()

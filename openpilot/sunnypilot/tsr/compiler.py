#!/usr/bin/env python3
"""
Compiles the networks for the GPU while the car is off, again after new model files or an update.

Networks from local_link are compiled next to the ones in use and only then take their place. So TSR keeps working with the old ones
if the car is turned on meanwhile, or if something is wrong with the new ones.
"""
import json
import multiprocessing
import shutil
import time
from pathlib import Path

from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.tsr import COMPILED, MODELS, NEW_COMPILED, NEW_MODELS, OLD_MODELS, STATE_FILE, Mode, get_mode, models_present
from openpilot.sunnypilot.tsr.networks import compile_networks, fingerprint, is_compiled
from openpilot.sunnypilot.tsr.sign_log import SignLog

INTERVAL = 10.  # s


def say(state: str, **more) -> None:
  """For link.py. state: compiling, ready or failed"""
  said = {"state": state, **more}
  try:
    if read_state() == said:
      return
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(said))
    tmp.replace(STATE_FILE)
  except OSError:
    cloudlog.exception("tsr: state")


def read_state() -> dict:
  try:
    said = json.loads(STATE_FILE.read_text())
    return said if isinstance(said, dict) else {}
  except (OSError, ValueError):
    return {}


def compile_child(answer, models: Path, compiled: Path, new: bool) -> None:
  try:
    times = compile_networks(models, compiled, lambda done: say("compiling", new=new, done=done))
    SignLog().message("GPU while parked: " + ", ".join(f"{name} {ms:.1f} ms" for name, ms in times.items()))
    answer.put(times)
  except Exception as e:
    cloudlog.exception("tsr: compiling failed")
    answer.put(f"{type(e).__name__}: {e}")


def compile_for(models: Path, compiled: Path, new: bool, log: SignLog, spawn) -> bool:
  log.message(f"compiling the {'new ' if new else ''}networks for the GPU, this takes a few minutes")
  say("compiling", new=new, done=0)
  start = time.monotonic()
  answers = spawn.Queue()
  child = spawn.Process(target=compile_child, args=(answers, models, compiled, new), daemon=True)  # its GPU memory is free again afterwards
  child.start()
  child.join()
  answer = answers.get(timeout=1.) if child.exitcode == 0 else f"exit code {child.exitcode}"
  if isinstance(answer, dict) and is_compiled(models, compiled):
    log.message(f"networks compiled in {time.monotonic() - start:.0f} s, TSR is ready")
    say("ready", new=new, times=answer)
    return True
  log.message(f"compiling failed, {'kept the old networks' if new else 'TSR disabled'}: {answer}")
  say("failed", new=new, error=str(answer)[:300])
  return False


def swap() -> None:
  """Puts the new networks in place once they're compiled. Also goes on after a power loss at any point in between"""
  if NEW_MODELS.exists() and is_compiled(NEW_MODELS, NEW_COMPILED):
    if MODELS.exists():
      shutil.rmtree(OLD_MODELS, ignore_errors=True)
      MODELS.rename(OLD_MODELS)
    NEW_MODELS.rename(MODELS)
  if NEW_COMPILED.exists() and not NEW_MODELS.exists():
    if is_compiled(MODELS, NEW_COMPILED):
      shutil.rmtree(COMPILED, ignore_errors=True)
      NEW_COMPILED.rename(COMPILED)
    else:
      shutil.rmtree(NEW_COMPILED)


def step(failed: set, log: SignLog, spawn, on: bool) -> None:
  """on: whether TSR is on. New networks are compiled in any case"""
  swap()
  if NEW_MODELS.exists():
    shutil.rmtree(NEW_COMPILED, ignore_errors=True)
    if models_present(NEW_MODELS) and compile_for(NEW_MODELS, NEW_COMPILED, True, log, spawn):
      swap()
    else:
      shutil.rmtree(NEW_MODELS)  # the server still has them
      shutil.rmtree(NEW_COMPILED, ignore_errors=True)
    return
  if not on or not models_present():
    return
  if is_compiled():
    said = read_state()
    if said.get("state") != "ready" and not (said.get("state") == "failed" and said.get("new")):  # what was wrong with new ones stays there
      say("ready")
    return
  key = fingerprint()
  if key not in failed and not compile_for(MODELS, COMPILED, False, log, spawn):
    failed.add(key)


def main() -> None:
  failed: set[str] = set()
  params, log, spawn = Params(), SignLog(), multiprocessing.get_context("spawn")
  while True:
    try:
      step(failed, log, spawn, get_mode(params) != Mode.off)
    except Exception:
      cloudlog.exception("tsr: compile process")
    time.sleep(INTERVAL)


if __name__ == "__main__":
  main()

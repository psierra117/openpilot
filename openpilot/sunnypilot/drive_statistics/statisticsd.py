#!/usr/bin/env python3
"""
Evaluates new recordings for the drive statistics. Only runs while the car is off (process_config.py).

The result of each minute is kept until its recording is done. So nothing is lost if the car is started or the deleter removes
minutes in between. A log that crashes this process gets one more try.
"""
import json
import os
import time
from pathlib import Path

from openpilot.common.hardware.hw import Paths
from openpilot.common.swaglog import cloudlog
from openpilot.common.utils import atomic_write
from openpilot.sunnypilot.drive_statistics import FOLDER
from openpilot.sunnypilot.drive_statistics.minute import read_minute
from openpilot.sunnypilot.drive_statistics.recordings import MINUTE, Recordings, on_device, summarize, unfinished

SETTLE_S = 60.  # after the start of this process, for loggerd to finish
IDLE_S = 60.
TRIES = 2
REST = 1.  # waits as long as the last minute took, so that it never uses a whole core


class Evaluator:
  def __init__(self, root: str, folder: Path = FOLDER, sleep=time.sleep):
    self._root, self._open, self._sleep = root, folder / "open", sleep
    self._recordings = Recordings(folder)

  def _read(self, file: Path) -> dict:
    try:
      data = json.loads(file.read_text())
      return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
      return {}

  def _write(self, file: Path, data: dict) -> None:
    file.parent.mkdir(parents=True, exist_ok=True)
    with atomic_write(str(file), overwrite=True) as f:
      json.dump(data, f, separators=(",", ":"))

  def _evaluate(self, log: Path, file: Path) -> None:
    before = self._read(file)
    if "minute" in before or before.get("tries", 0) >= TRIES:
      return
    try:
      modified = log.stat().st_mtime
    except OSError:  # deleted meanwhile
      return
    self._write(file, {"tries": before.get("tries", 0) + 1})
    begin, minute = time.monotonic(), {}
    try:
      minute = read_minute(log)
    except FileNotFoundError:
      file.unlink()
      return
    except Exception:
      cloudlog.exception("drive statistics: log")
    self._write(file, {"tries": TRIES, "minute": minute, "modified": modified})
    self._sleep((time.monotonic() - begin) * REST)

  def step(self) -> bool:
    """Evaluates one recording. Returns whether there was one"""
    found = on_device(self._root)
    begun = {m[1] for f in self._open.glob("*.json") if (m := MINUTE.fullmatch(f.stem))}
    todo = sorted({*unfinished(found, self._recordings), *begun})
    if not todo:
      return False
    name = todo[0]
    for number, log in sorted(found.get(name, {}).items()):
      self._evaluate(log, self._open / f"{name}--{number}.json")

    files = sorted((int(m[2]), f) for f in self._open.glob(f"{name}--*.json") if (m := MINUTE.fullmatch(f.stem)))
    results = [self._read(f) for _, f in files]
    good = [r for r in results if (r.get("minute") or {}).get("length")]
    if files:
      line = summarize(name, [r["minute"] for r in good], good[0]["modified"]) if good else {"name": name}
      self._recordings.add([line | {"tried": len(files)}])
    for _, f in files:
      f.unlink()
    return True


def main() -> None:
  os.nice(19)
  time.sleep(SETTLE_S)
  evaluator = Evaluator(Paths.log_root())
  while True:
    try:
      busy = evaluator.step()
    except OSError:  # the storage is full
      cloudlog.exception("drive statistics: failed")
      busy = False
    if not busy:
      time.sleep(IDLE_S)


if __name__ == "__main__":
  main()

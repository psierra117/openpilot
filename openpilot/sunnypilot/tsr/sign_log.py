"""The log in /data/tsr/log, one file per start, 20 MB in total. No position, nothing is uploaded.

time (UTC) | route--segment, frame | camera 50 | map 60 | set 60 | accepted
"""
import time
from pathlib import Path

from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.tsr import LOGS

MAX_BYTES = 20 * 1024 * 1024


class SignLog:
  """Never raises: a full disk doesn't stop the recognition"""
  def __init__(self, folder: Path = LOGS, max_bytes: int = MAX_BYTES):
    self.folder, self.max_bytes = folder, max_bytes
    self.file = None

  def _write(self, line: str) -> None:
    try:
      if self.file is None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._prune()
        self.file = open(self.folder / time.strftime("%Y-%m-%d_%H-%M-%S.txt", time.gmtime()), "a", buffering=1)
      self.file.write(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} | {line}\n")
    except OSError:
      cloudlog.exception("tsr: log")
      self.file = None

  def _prune(self) -> None:
    files = sorted(self.folder.glob("*.txt"))
    total = sum(f.stat().st_size for f in files)
    while files and total > 0.9 * self.max_bytes:
      total -= files[0].stat().st_size
      files.pop(0).unlink()

  def message(self, text: str) -> None:
    cloudlog.info(f"tsr: {text}")
    self._write(text)

  def sign(self, where: str, camera: str, map_limit: int, set_speed: int, reaction: str, extras: list[str]) -> None:
    fields = [where, f"camera {camera}", f"map {map_limit or '-'}", f"set {set_speed or '-'}", reaction]
    self._write(" | ".join(fields + ([", ".join(extras)] if extras else [])))

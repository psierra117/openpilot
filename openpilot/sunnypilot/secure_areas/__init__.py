"""
No video from military sites and airports (PauseVideoSecureAreas).

secure_areasd compares the position with the areas in AREAS_FILE and says for how long video may be recorded. Without a word
from it encoderd doesn't run: no position, no area file or an error mean no video. encoderd makes the videos of all cameras and
the thumbnails in the log. loggerd, and with it the log, goes on. The cameras too, the driving model needs them.

When video starts or stops, loggerd starts again (together with encoderd), as at the beginning of a drive: a new route, and a second or two
are missing in the log. encoderd starting much later than loggerd can crash it: a segment of the video that is closed before its
first keyframe has no header. Without a new start when video stops, sound would be added to the last video.
"""
import time
from pathlib import Path

PARAM = "PauseVideoSecureAreas"
STATUS_PARAM = "SecureAreasStatus"  # which areas are installed, for the settings
AREAS_FILE = Path("/data/secure_areas/areas.npz")  # made by update_areas.py
ALLOWED_UNTIL = Path("/dev/shm/video_allowed_until")
LAST_CLEARANCE_FILE = AREAS_FILE.with_name("last_clearance.json")
IN_AREA_UNTIL = Path("/dev/shm/secure_area_until")  # for the screen
VALID_S = 3.


def _say(path: Path) -> None:
  tmp = path.with_suffix(".tmp")
  tmp.write_text(str(time.monotonic() + VALID_S))
  tmp.replace(path)


def _said(path: Path) -> bool:
  try:
    return 0. < float(path.read_text()) - time.monotonic() <= VALID_S
  except (OSError, ValueError):
    return False


def allow_video() -> None:
  _say(ALLOWED_UNTIL)


def stop_video() -> None:
  ALLOWED_UNTIL.unlink(missing_ok=True)  # now, not when it expires


def video_allowed() -> bool:
  """Called by the manager: never raises"""
  return _said(ALLOWED_UNTIL)


def show_in_area() -> None:
  _say(IN_AREA_UNTIL)


def in_area() -> bool:
  return _said(IN_AREA_UNTIL)


class Recording:
  """Whether loggerd and encoderd should run. The manager asks for loggerd first, then for encoderd"""
  def __init__(self, loggerd_exists):
    self._loggerd_exists = loggerd_exists
    self._with_video = False  # this loggerd started together with encoderd

  def loggerd(self, log: bool, video: bool) -> bool:
    if not log:
      self._with_video = False
    elif video != self._with_video:
      if self._loggerd_exists():
        return False
      self._with_video = video
    return log

  def encoderd(self, log: bool, video: bool) -> bool:
    return video and (self._with_video or not log)

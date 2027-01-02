"""
Traffic Sign Recognition: reads speed limit signs with the road camera and offers them to Speed Limit Assist.

rules.py        when several pictures of a sign become a sign
vision.py       pictures for the networks, and what their outputs mean
networks.py     the networks on the GPU, compiled once while the car is off (compiler.py is that process)
link.py         for local_link: how far that is, and new networks from the local connect server
tsrd.py         the process that runs while driving
sign_log.py     the log in /data/tsr/log
Speed Limit Assist's side is selfdrive/controls/lib/speed_limit/camera_limit.py
"""
import os
from enum import IntEnum
from pathlib import Path

ROOT = Path(os.environ.get("TSR_ROOT", "/data/tsr"))
MODELS = ROOT / "models"
COMPILED = ROOT / "compiled"
LOGS = ROOT / "log"
# New networks from local_link. They only take the place of the others once they're compiled and checked
NEW_MODELS, NEW_COMPILED = ROOT / "new", ROOT / "new_compiled"
OLD_MODELS = ROOT / "replaced"
STATE_FILE = ROOT / "state.json"

PARAM = "TrafficSignRecognition"
SERVICE = "customReservedRawData0"  # JSON: a reserved service, so that the prebuilt loggerd records it

NETWORKS = ("detector", "classifier", "supplementary", "text")
MODEL_FILES = ("model.json", *(f"{n}.onnx" for n in NETWORKS))


class Mode(IntEnum):
  off = 0
  show_only = 1
  assist = 2


def models_present(folder: Path = MODELS) -> bool:
  return all((folder / name).is_file() for name in MODEL_FILES)


def new_networks() -> bool:
  """Somebody wants them, so they're also compiled while TSR is off"""
  return NEW_MODELS.exists() or NEW_COMPILED.exists()


def get_mode(params) -> Mode:
  try:
    return Mode(params.get(PARAM, return_default=True) or 0)
  except ValueError:
    return Mode.off

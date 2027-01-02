"""Traffic Sign Recognition on the local connect server's page (local_link): what is installed, how far compiling is, and new networks"""
import hashlib
import json
import re
import shutil
from urllib.parse import urlencode

from openpilot.sunnypilot.local_link import Refused
from openpilot.sunnypilot.tsr import MODEL_FILES, MODELS, NETWORKS, NEW_MODELS, ROOT, get_mode, models_present
from openpilot.sunnypilot.tsr.compiler import read_state
from openpilot.sunnypilot.tsr.networks import ModelError, read_info

RECEIVED = ROOT / "receiving"
OPTIONAL = "reference.npz"
MAX_FILE = 60_000_000


def network_id(digests: dict[str, str]) -> str:
  """The same on the server"""
  return hashlib.sha256("".join(f"{name} {digests[name]}\n" for name in sorted(digests)).encode()).hexdigest()[:16]


class TsrLink:
  def __init__(self, params):
    self._params = params
    self._seen: tuple | None = None
    self._installed: dict | None = None

  def _find_installed(self) -> dict | None:
    """The files are only read again when they have changed"""
    try:
      files = [MODELS / name for name in (*MODEL_FILES, OPTIONAL) if (MODELS / name).is_file()]
      if not models_present():
        return None
      seen = tuple((f.name, (stat := f.stat()).st_mtime_ns, stat.st_size, stat.st_ino) for f in files)
      if seen != self._seen:
        digests = {f.name: hashlib.sha256(f.read_bytes()).hexdigest() for f in files}
        created = json.loads((MODELS / "model.json").read_text()).get("created")
        self._installed = {"id": network_id(digests), "created": str(created or "")[:40], "since": round((MODELS / "model.json").stat().st_mtime)}
        self._seen = seen
      return self._installed
    except (OSError, ValueError, AttributeError):
      return None

  def state(self) -> dict:
    said = read_state()
    waiting = NEW_MODELS.exists()
    if waiting and not (said.get("state") == "compiling" and said.get("new")):
      said = {"state": "waiting", "new": True}  # the compiler starts within some seconds
    return {"mode": int(get_mode(self._params)), "installed": self._find_installed(), "networks": list(NETWORKS), "compiler": said, "busy": waiting}

  def install(self, client, network, files) -> None:
    """Downloads them next to the ones in use, compiler.py does the rest"""
    if not isinstance(network, str) or not re.fullmatch(r"[0-9a-f]{16}", network) or not isinstance(files, dict):
      raise Refused("value")
    if not set(MODEL_FILES) <= files.keys() <= {*MODEL_FILES, OPTIONAL}:
      raise Refused("files")
    for about in files.values():
      if not isinstance(about, dict) or type(about.get("size")) is not int or not 0 < about["size"] <= MAX_FILE or \
         not re.fullmatch(r"[0-9a-f]{64}", str(about.get("sha256"))):
        raise Refused("value")
    if NEW_MODELS.exists():
      raise Refused("busy")
    shutil.rmtree(RECEIVED, ignore_errors=True)
    RECEIVED.mkdir(parents=True)
    try:
      for name, about in files.items():
        client.fetch("/v1/link/network?" + urlencode({"id": network, "name": name}), str(RECEIVED / name), about["size"], about["sha256"])
      read_info(RECEIVED)
      if not self._params.get_bool("IsOffroad"):
        raise Refused("driving")
      RECEIVED.rename(NEW_MODELS)
    except (ModelError, KeyError, ValueError, TypeError) as e:
      raise Refused("network") from e
    finally:
      shutil.rmtree(RECEIVED, ignore_errors=True)

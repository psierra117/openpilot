"""The networks on the GPU with tinygrad.

Compiling takes minutes, so it's done once, while the car is off (compiler.py). While driving only the result is loaded.
On the comma the GPU also runs the driving model. This process uses the lowest priority there, the driving model has 8.
"""
import hashlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from openpilot.sunnypilot.tsr import COMPILED, MODEL_FILES, MODELS, NETWORKS
from openpilot.sunnypilot.tsr.rules import CHARACTERS, CLASSES, SUPPLEMENTARY
from openpilot.sunnypilot.tsr.vision import CLASSIFIER_PX, ROI_H, STRIDE, SUPPLEMENTARY_PX, TEXT_PX, WIDTH

VERSION = 2  # of compile_networks() below
GPU_PRIORITY = 15  # KGSL: 0 is the highest, 15 the lowest
DETECTOR_BYTES = ROI_H * WIDTH * 3 // 2  # NV12
CROPS = {"classifier": CLASSIFIER_PX, "supplementary": SUPPLEMENTARY_PX, "text": TEXT_PX}
OUTPUTS = {"detector": (1, 4, ROI_H // STRIDE, WIDTH // STRIDE), "classifier": (1, len(CLASSES)), "supplementary": (1, len(SUPPLEMENTARY)),
           "text": (1, 2 * 5 * len(CHARACTERS))}
FLOAT32 = ("classifier", "text")  # Qualcomm's compiler crashes with their 16 bit version, the time is about the same
MAX_DIFFERENCE = 0.05  # of the outputs as probabilities, compared to the reference


class ModelError(Exception):
  pass


def setup_tinygrad() -> None:
  """Before the first import of tinygrad in this process"""
  from openpilot.common.hardware import COMMA_HARDWARE
  os.environ["GMMU"] = "0"
  if COMMA_HARDWARE:
    os.environ.update(DEV="QCOM", IMAGE="1", FLOAT16="1", OPENPILOT_HACKS="1")
    import tinygrad.runtime.ops_qcom as qcom
    flag = qcom.flag
    # replaced on purpose, to give this process its own GPU priority
    qcom.flag = lambda name, value: flag(name, GPU_PRIORITY if name == "KGSL_CONTEXT_PRIORITY" else value)  # ty: ignore[invalid-assignment]
  else:
    os.environ.setdefault("DEV", "CPU")


def read_info(folder: Path = MODELS) -> dict:
  info = json.loads((folder / "model.json").read_text())
  for name, expected in (("classes", list(CLASSES)), ("supplementary", list(SUPPLEMENTARY)), ("characters", CHARACTERS)):
    if info.get(name) != expected:
      raise ModelError(f"model.json: {name} differ from openpilot/sunnypilot/tsr/rules.py")
  if not 0. < float(info["threshold"]) < 1.:
    raise ModelError("model.json: threshold has to be between 0 and 1")
  return info


def fingerprint(folder: Path = MODELS) -> str:
  """Changes with the model files, tinygrad and this file's version"""
  from openpilot.sunnypilot.modeld_v2.helpers import tinygrad_identity
  digest = hashlib.sha256(f"{VERSION} {tinygrad_identity()}".encode())
  for name in (*MODEL_FILES, "reference.npz"):
    if (folder / name).is_file():
      digest.update(name.encode() + (folder / name).read_bytes())
  return digest.hexdigest()


def bundle_path(folder: Path = COMPILED) -> Path:
  return folder / "networks.bundle"


def is_compiled(models: Path = MODELS, compiled: Path = COMPILED) -> bool:
  try:
    return bundle_path(compiled).is_file() and (compiled / "fingerprint").read_text() == fingerprint(models)
  except OSError:
    return False


def example_input(name: str) -> np.ndarray:
  rng = np.random.default_rng(0)
  if name == "detector":
    return rng.integers(16, 236, DETECTOR_BYTES, dtype=np.uint8)
  return rng.uniform(-1, 1, (1, 3, CROPS[name], CROPS[name])).astype(np.float32)


def graph(name: str, path: Path):
  from tinygrad import Tensor
  from tinygrad.nn.onnx import OnnxRunner
  net = OnnxRunner(path)

  def crop(x):
    return net({"image": x})["output"].float().contiguous().realize()

  def detector(x):
    n = ROI_H * WIDTH
    y = (x[:n].reshape(ROI_H, WIDTH).float() - 16) * (298 / 256)
    uv = x[n:].reshape(ROI_H // 2, WIDTH // 2, 2).float() - 128

    def full(plane):
      return plane.reshape(ROI_H // 2, 1, WIDTH // 2, 1).expand(ROI_H // 2, 2, WIDTH // 2, 2).reshape(ROI_H, WIDTH)
    u, v = full(uv[..., 0]), full(uv[..., 1])
    rgb = Tensor.stack(y + v * (409 / 256), y - u * (100 / 256) - v * (208 / 256), y + u * (516 / 256))
    return crop((rgb.clip(0, 255) / 127.5 - 1).unsqueeze(0))

  return detector if name == "detector" else crop


def compile_network(name: str, path: Path, float16: bool) -> tuple:
  from tinygrad import Device, Tensor, TinyJit
  from tinygrad.helpers import FLOAT16, Context
  from openpilot.sunnypilot.modeld_v2.plain_artifact_compiler import capture_frame, record_kernel_linear, serialize_jit

  with Context(FLOAT16=int(float16 and bool(FLOAT16.value))):
    kwargs = {"x": Tensor(example_input(name), device=Device.DEFAULT).realize()}
    run = TinyJit(graph(name, path), prune=True)
    with record_kernel_linear() as recorded:
      run(**kwargs)
      shape = run(**kwargs).shape
      check, _ = capture_frame(run, kwargs)
    if shape != OUTPUTS[name]:
      raise ModelError(f"{name}.onnx: output is {shape} instead of {OUTPUTS[name]}")
    assert len(recorded) == 1, f"expected one captured kernel list, got {len(recorded)}"
    return serialize_jit(run, recorded[0], check)


def compile_networks(models: Path = MODELS, compiled: Path = COMPILED, progress: Callable[[int], None] = lambda done: None) -> dict[str, float]:
  """Minutes. progress: how many networks are done. Returns the ms each network takes with the GPU to itself.
  Raises if a network has the wrong format or the GPU's result is wrong"""
  setup_tinygrad()
  from openpilot.sunnypilot.modeld_v2.helpers import write_bundle

  read_info(models)
  compiled.mkdir(parents=True, exist_ok=True)
  (compiled / "fingerprint").unlink(missing_ok=True)
  key = fingerprint(models)
  parts = {}
  cwd = os.getcwd()
  os.chdir(compiled)  # serialize_jit puts its temporary file here
  try:
    for done, name in enumerate(NETWORKS):
      progress(done)
      path, float16 = models / f"{name}.onnx", name not in FLOAT32
      try:
        try:
          parts[name] = compile_network(name, path, float16)
        except RuntimeError:  # the compiler crashed, the other version can work
          parts[name] = compile_network(name, path, not float16)
      except ModelError:
        raise
      except Exception as e:
        raise ModelError(f"{name}.onnx: {type(e).__name__}: {e}") from e
  finally:
    os.chdir(cwd)
  progress(len(NETWORKS))
  tmp = bundle_path(compiled).with_suffix(".tmp")
  write_bundle(str(tmp), parts)
  tmp.replace(bundle_path(compiled))

  networks = Networks(models, compiled, check=False)
  networks.self_test(models / "reference.npz")
  times = networks.measure()
  (compiled / "fingerprint").write_text(key)
  return times


class Networks:
  """setup_tinygrad() has to be called first"""
  def __init__(self, models: Path = MODELS, compiled: Path = COMPILED, check: bool = True):
    if check and not is_compiled(models, compiled):
      raise ModelError("networks not compiled for this version")
    from tinygrad import Device, Tensor
    from openpilot.sunnypilot.modeld_v2.helpers import load_model
    self.threshold = float(read_info(models)["threshold"])
    self.jits = load_model(str(bundle_path(compiled)))
    self.host, self.source, self.device = {}, {}, {}
    for name in NETWORKS:
      self.host[name] = np.zeros_like(example_input(name))
      self.source[name] = Tensor(self.host[name], device="NPY")._buffer()
      self.device[name] = Tensor(self.host[name].copy(), device=Device.DEFAULT).contiguous().realize()

  def run(self, name: str, x: np.ndarray | None = None) -> np.ndarray:
    """x: the input, or None if host[name] is already filled"""
    if x is not None:
      self.host[name][...] = x
    self.device[name]._buffer().copy_from(self.source[name])
    return self.jits[name](x=self.device[name]).numpy()

  def self_test(self, reference: Path) -> bool:
    """reference.npz is optional: "<network>_input" and the "<network>_output" it has to give, for each network"""
    if not reference.is_file():
      return False
    with np.load(reference) as data:
      for name in NETWORKS:
        for x, expected in zip(data[f"{name}_input"], data[f"{name}_output"], strict=True):
          got = self.run(name, x.reshape(self.host[name].shape)).reshape(expected.shape)
          difference = float(np.abs(self._probability(got) - self._probability(expected)).max())
          if not difference < MAX_DIFFERENCE:
            raise ModelError(f"{name}: the GPU's result differs from the reference by {difference:.3f}")
    return True

  def measure(self, runs: int = 20) -> dict[str, float]:
    times = {}
    for name in NETWORKS:
      x = example_input(name)
      took = []
      for _ in range(runs):
        start = time.perf_counter()
        self.run(name, x)
        took.append(1e3 * (time.perf_counter() - start))
      times[name] = float(np.median(took))
    return times

  @staticmethod
  def _probability(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30, 30)))

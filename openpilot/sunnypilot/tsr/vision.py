"""Pictures for the networks, and what their outputs mean. The networks were trained with exactly these functions."""
import re

import numpy as np

from openpilot.sunnypilot.tsr.rules import CHARACTERS, CLASSES, ENDS, NUMBERS, SUPPLEMENTARY, TEXT_LENGTH, Detection

WIDTH, HEIGHT = 1344, 760  # comma four, road camera
ROI_Y, ROI_H = 40, 416  # the detector sees these rows: around the horizon
STRIDE = 8  # px per cell of the detector's output
CLASSIFIER_PX, CLASSIFIER_MARGIN = 48, 1.25
SUPPLEMENTARY_PX, TEXT_PX = 64, 96
SUPPLEMENTARY_BELOW, SUPPLEMENTARY_MARGIN = 0.98, 1.40  # center this many diameters below the sign, and this large
SUPPLEMENTARY_MIN, TEXT_MIN = 20, 32  # px, smaller signs aren't legible
TEXT_CONF = 0.7
MAX_SIGNS = 8


class Frame:
  """An NV12 picture of the camera. Only the parts that are needed are converted"""
  def __init__(self, data, stride: int, uv_offset: int, width: int = WIDTH, height: int = HEIGHT):
    self.data = data if isinstance(data, np.ndarray) else np.frombuffer(data, np.uint8)
    self.stride, self.uv_offset, self.width, self.height = stride, uv_offset, width, height

  def _planes(self, x0: int, y0: int, w: int, h: int):
    y = self.data[y0 * self.stride:(y0 + h) * self.stride].reshape(h, self.stride)[:, x0:x0 + w]
    start = self.uv_offset + y0 // 2 * self.stride
    uv = self.data[start:start + h // 2 * self.stride].reshape(h // 2, self.stride)[:, x0:x0 + w]
    return y, uv

  def detector_input(self, out: np.ndarray) -> None:
    y, uv = self._planes(0, ROI_Y, WIDTH, ROI_H)
    n = ROI_H * WIDTH
    out[:n] = y.reshape(-1)
    out[n:] = uv.reshape(-1)

  def rgb(self, x0: int, y0: int, w: int, h: int) -> np.ndarray:
    """BT.601, limited range. x0, y0, w and h are even"""
    y, uv = self._planes(x0, y0, w, h)
    y = 298 * (y.astype(np.int32) - 16)
    uv = uv.reshape(h // 2, w // 2, 2).astype(np.int32).repeat(2, 0).repeat(2, 1) - 128
    u, v = uv[..., 0], uv[..., 1]
    rgb = np.stack((y + 409 * v, y - 100 * u - 208 * v, y + 516 * u), -1)
    return np.clip((rgb + 128) >> 8, 0, 255).astype(np.uint8)

  def crop(self, cx: float, cy: float, side: float, px: int) -> np.ndarray:
    """The square around (cx, cy) as px x px, bilinear, the picture's edge is repeated"""
    n = max(1, int(round(side / px)))  # average when scaling down, otherwise the digits flicker
    k = px * n
    xs = np.clip(cx - side / 2 + (np.arange(k) + 0.5) * side / k - 0.5, 0, self.width - 1)
    ys = np.clip(cy - side / 2 + (np.arange(k) + 0.5) * side / k - 0.5, 0, self.height - 1)
    x0, y0 = np.floor(xs).astype(int), np.floor(ys).astype(int)
    x1, y1 = np.minimum(x0 + 1, self.width - 1), np.minimum(y0 + 1, self.height - 1)
    fx, fy = (xs - x0)[None, :, None], (ys - y0)[:, None, None]
    left, top = int(x0[0]) & ~1, int(y0[0]) & ~1
    rgb = self.rgb(left, top, (int(x1[-1]) - left + 2) & ~1, (int(y1[-1]) - top + 2) & ~1)
    x0, x1, y0, y1 = x0 - left, x1 - left, y0 - top, y1 - top
    upper = rgb[y0][:, x0] * (1 - fx) + rgb[y0][:, x1] * fx
    lower = rgb[y1][:, x0] * (1 - fx) + rgb[y1][:, x1] * fx
    out = upper * (1 - fy) + lower * fy
    if n > 1:
      out = out.reshape(px, n, px, n, 3).mean((1, 3))
    return (out.astype(np.float32) / 127.5 - 1.0).transpose(2, 0, 1)[None]


def find_signs(grid: np.ndarray, threshold: float) -> list[tuple[float, float, float]]:
  """The detector's output (4, 52, 168) -> [(x, y, diameter)], the surest first"""
  p = 1.0 / (1.0 + np.exp(-np.clip(grid[0], -30, 30)))
  padded = np.pad(p, 1, constant_values=0.0)
  around = np.max([padded[1 + dy:1 + dy + p.shape[0], 1 + dx:1 + dx + p.shape[1]] for dy in (-1, 0, 1) for dx in (-1, 0, 1)], axis=0)
  ys, xs = np.where((p >= threshold) & (p >= around))
  found: list[tuple[float, float, float]] = []
  for i in np.argsort(-p[ys, xs])[:MAX_SIGNS * 3]:
    row, col = int(ys[i]), int(xs[i])
    s = float(np.exp(np.clip(grid[3, row, col], -3, 5)) * STRIDE)
    x = float((col + 0.5 + grid[1, row, col]) * STRIDE)
    y = float((row + 0.5 + grid[2, row, col]) * STRIDE) + ROI_Y
    if all((x - a) ** 2 + (y - b) ** 2 > (0.5 * max(s, d)) ** 2 for a, b, d in found):
      found.append((x, y, s))
    if len(found) >= MAX_SIGNS:
      break
  return found


def softmax(z: np.ndarray) -> np.ndarray:
  p = np.exp(z - z.max(-1, keepdims=True))
  return p / p.sum(-1, keepdims=True)


def to_meters(text: str) -> int:
  """"800m" -> 800, "1,5k" -> 1500, 0 if it makes no sense"""
  m = re.fullmatch(r"(\d{1,4}|\d{1,2},\d)(m|k)", text)
  if not m or (m[1].startswith("0") and not m[1].startswith("0,")) or (m[2] == "m" and "," in m[1]):
    return 0
  meters = round(float(m[1].replace(",", ".")) * (1000 if m[2] == "k" else 1))
  return meters if (20 <= meters <= 9000 if m[2] == "m" else 100 <= meters <= 50000) else 0


def read_length(z: np.ndarray) -> int:
  """The text network's first line, only if all of its characters together are sure"""
  p = softmax(z.reshape(2, TEXT_LENGTH, len(CHARACTERS))[0])
  if p.max(-1).prod() < TEXT_CONF:
    return 0
  return to_meters("".join(CHARACTERS[int(k)] for k in p.argmax(-1)).rstrip())


def read_signs(frame: Frame, grid: np.ndarray, threshold: float, run) -> list[Detection]:
  """run(network, input) -> output"""
  detections = []
  for x, y, s in find_signs(grid, threshold):
    p = softmax(run("classifier", frame.crop(x, y, s * CLASSIFIER_MARGIN, CLASSIFIER_PX))[0])
    d = Detection(CLASSES[int(p.argmax())], float(p.max()), x, y, s)
    detections.append(d)
    if d.cls not in NUMBERS + ENDS or s < SUPPLEMENTARY_MIN:
      continue
    below = (x, y + s * SUPPLEMENTARY_BELOW, s * SUPPLEMENTARY_MARGIN)
    scores = run("supplementary", frame.crop(*below, SUPPLEMENTARY_PX))[0]
    d.supplementary = tuple(k for k, z in zip(SUPPLEMENTARY, scores, strict=True) if z > 0)
    if s >= TEXT_MIN and {"length", "distance"} & set(d.supplementary):
      d.length = read_length(run("text", frame.crop(*below, TEXT_PX))[0])
  return detections

import json
import re
from types import SimpleNamespace

import numpy as np
import pytest

from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.sunnypilot import tsr
from openpilot.sunnypilot.tsr import Mode, compiler, networks, tsrd
from openpilot.sunnypilot.tsr.rules import CHARACTERS, CLASSES, SUPPLEMENTARY, Detection, Plausibility, Roadworks, Sign, SignTracker
from openpilot.sunnypilot.tsr.sign_log import SignLog
from openpilot.sunnypilot.tsr.tsrd import UNREADABLE_LENGTH_M, to_message
from openpilot.sunnypilot.tsr.vision import HEIGHT, STRIDE, WIDTH, Frame, find_signs, read_length, read_signs, to_meters
from openpilot.system.manager.process_config import managed_processes, traffic_sign_recognition

HZ = 5


def drive_past(*signs, seconds=4, v=20., grow=True):
  """signs: (class, x offset, kwargs). Seen from 24 to 60 px, then gone"""
  tracker, found = SignTracker(), []
  for i in range((seconds + 3) * HZ):
    detections = []
    if i < seconds * HZ:
      s = 24. + (36. * i / (seconds * HZ) if grow else 0.)
      for cls, side_m, extra in signs:
        kwargs = {"conf": 0.99, "supplementary": ()} | extra
        detections.append(Detection(cls if isinstance(cls, str) else cls[i % len(cls)], kwargs["conf"], 672 + side_m * s / 0.75, 330., s,
                                    kwargs["supplementary"], kwargs.get("length", 0)))
    found += tracker.update(detections, i / HZ, v)
  return [s for s in found if s.kind != "unclear"]


def test_a_sign():
  sign, = drive_past(("80", 3., {}))
  assert (sign.kind, sign.limit, sign.conditional, sign.second) == ("limit", 80, False, False)
  assert drive_past(("end_all", 3., {}))[0].kind == "end"


@pytest.mark.parametrize("signs,kwargs", [
  ([("80", 3., {})], {"grow": False}),  # moves with the car
  ([("80", 3., {})], {"v": 0.}),
  ([("80", 3., {"conf": 0.9})], {}),  # never surely read
  ([(("80", "60"), 3., {})], {}),  # pictures disagree
  ([("80", 3., {}), ("100", -3., {})], {}),  # different ones left and right
  ([(("80", "crossed_out", "80"), 3., {})], {}),
  ([("town_entry", 3., {})], {}),  # no 50 from a town sign
  ([("other", 3., {})], {}),
])
def test_rather_nothing(signs, kwargs):
  assert drive_past(*signs, **kwargs) == []


def test_two_limits_at_one_place():
  first, second = drive_past(("100", 3., {}), ("80", 6., {"supplementary": ("wet",)}))
  assert (first.limit, first.second, second.limit, second.second, second.supplementary) == (100, False, 80, True, ("wet",))
  first, = drive_past(("100", 3., {}), ("80", 6., {"supplementary": ("trucks",)}))
  assert first.limit == 100


def test_trucks_only_needs_to_be_sure():
  assert drive_past(("30", 3., {"supplementary": ("trucks",)}))[0].trucks_only
  tracker = SignTracker()
  found = []
  for i in range(35):
    kind = ("trucks",) if i % 2 else ("other",)
    found += tracker.update([Detection("30", 0.99, 760., 330., 24. + 2 * i, kind)] if i < 20 else [], i / HZ, 20.)
  assert found[0].conditional and not found[0].trucks_only
  message = tsrd.to_message(found[0], 1)
  assert message["uncertain"] and message["limit"] == 30


@pytest.mark.parametrize("supplementary,length,limit,expected", [
  (("length",), 800, 30, (800, 0)), (("length",), 0, 30, (300, 0)), (("length",), 0, 70, (0, 0)),
  (("distance",), 200, 70, (0, 200)), (("distance",), 0, 70, (0, -1)), ((), 0, 70, (0, 0)),
])
def test_length_and_distance(supplementary, length, limit, expected):
  sign, = drive_past((str(limit), 3., {"supplementary": supplementary, "length": length}))
  message = tsrd.to_message(sign, 1)
  assert (message["length"], message["distance"]) == expected


@pytest.mark.parametrize("text,meters", [("800m", 800), ("1,5k", 1500), ("0,8k", 800), ("3k", 3000), ("5m", 0), ("05m", 0), ("8", 0), ("1,5m", 0), ("", 0)])
def test_to_meters(text, meters):
  assert to_meters(text) == meters
  z = np.zeros((2, 5, len(CHARACTERS)))
  for i, c in enumerate(text.ljust(5)):
    z[0, i, CHARACTERS.index(c)] = 12.
  assert read_length(z.reshape(-1)) == meters
  assert read_length(z.reshape(-1) * 0.1) == 0


def nv12_frame(stride=1408, y_height=768):
  rng = np.random.default_rng(0)
  data = np.zeros(stride * (y_height + HEIGHT // 2), np.uint8)
  y = data[:stride * HEIGHT].reshape(HEIGHT, stride)
  uv = data[stride * y_height:].reshape(HEIGHT // 2, stride)
  y[:, :WIDTH] = rng.integers(16, 236, (HEIGHT, WIDTH))
  uv[:, :WIDTH] = rng.integers(16, 240, (HEIGHT // 2, WIDTH))
  y[:, WIDTH:], uv[:, WIDTH:] = 255, 255  # padding, must never be read
  return Frame(data, stride, stride * y_height), y[:, :WIDTH], uv[:, :WIDTH]


def test_the_cameras_padding_is_skipped():
  frame, y, uv = nv12_frame()
  out = np.zeros(networks.DETECTOR_BYTES, np.uint8)
  frame.detector_input(out)
  assert (out[:416 * WIDTH] == y[40:456].reshape(-1)).all() and (out[416 * WIDTH:] == uv[20:228].reshape(-1)).all()
  full = frame.rgb(0, 0, WIDTH, HEIGHT)
  for box in ((100, 60, 48, 32), (1320, 700, 24, 60)):
    x0, y0, w, h = box
    assert (frame.rgb(*box) == full[y0:y0 + h, x0:x0 + w]).all()


@pytest.mark.parametrize("cx,cy,side,px", [(700, 300, 60, 48), (3, 45, 80, 48), (1342, 758, 141, 96), (900.3, 200.7, 20, 64), (5, 5, 300, 64)])
def test_crop_is_the_same_as_from_the_whole_picture(cx, cy, side, px):
  frame, _, _ = nv12_frame()
  got = frame.crop(cx, cy, side, px)
  full = frame.rgb(0, 0, WIDTH, HEIGHT)
  frame.rgb = lambda x0, y0, w, h: full[y0:y0 + h, x0:x0 + w]
  assert got.shape == (1, 3, px, px) and np.allclose(got, frame.crop(cx, cy, side, px))


def test_reads_what_the_networks_say():
  frame, _, _ = nv12_frame()
  grid = np.full((4, 416 // STRIDE, WIDTH // STRIDE), 0., np.float32)
  grid[0] = -8.
  grid[:, 20, 100] = 5., 0.2, -0.1, np.log(5.)  # 40 px
  grid[0, 20, 101] = 4.  # the same sign
  assert find_signs(grid, 0.6) == [pytest.approx(((100.7) * 8, 20.4 * 8 + 40, 40.))]
  used = []

  def run(name, x):
    used.append((name, x.shape[-1]))
    out = np.zeros(networks.OUTPUTS[name], np.float32) - 5.
    if name == "classifier":
      out[0, CLASSES.index("30")] = 9.
    elif name == "supplementary":
      out[0, SUPPLEMENTARY.index("length")] = 3.
    else:
      for i, c in enumerate("800m "):
        out[0, i * len(CHARACTERS) + CHARACTERS.index(c)] = 9.
    return out
  d, = read_signs(frame, grid, 0.6, run)
  assert (d.cls, d.supplementary, d.length) == ("30", ("length",), 800) and used == [("classifier", 48), ("supplementary", 64), ("text", 96)]


def test_reporter_logs_each_reaction_once(tmp_path):
  log = SignLog(tmp_path)
  reporter = tsrd.Reporter(log)
  sign, = drive_past(("50", 3., {"supplementary": ("time",)}))
  reporter.add(sign, 100., "route--3, 12", 60, 60)
  sign_id, = [s["id"] for s in json.loads(reporter.message(100., 60.))["signs"]]
  for reactions in ([(sign_id, "accepted")], [(sign_id, "accepted"), (7, "expired")], [(sign_id, "accepted"), (sign_id, "overridden")]):
    reporter.react(reactions, 101.)
  sure, = drive_past(("30", 3., {"supplementary": ("trucks",)}))
  reporter.add(sure, 102., "route--3, 50", 0, 0)
  lines = [line for f in tmp_path.glob("*.txt") for line in f.read_text().splitlines()]
  assert len(lines) == 3
  assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \| route--3, 12 \| camera 50 \| map 60 \| set 60 \| accepted \| time_restricted, \d\dpx, 100%", lines[0])
  assert "overridden" in lines[1] and "camera 30 | map - | set - | ignored | trucks_only" in lines[2]
  assert json.loads(reporter.message(120., 60.))["signs"] == []


def test_subscribes_only_to_what_is_sent():
  assert not [s for s in tsrd.SUBSCRIBED if s.endswith("EncodeIdx")]
  assert messaging.SubMaster(tsrd.SUBSCRIBED)[tsrd.VIDEO].idx.segmentNum == 0


def test_the_log_names_the_picture_with_the_sign():
  tracker, places = SignTracker(), tsrd.Places()
  found = []
  for i in range(35):  # the last picture with the sign is number 19, the next segment starts right after it
    segment, frame = (3, 1120 + 4 * i) if i < 20 else (4, 4 * (i - 20))
    places.add(i / HZ, "route", segment, frame)
    detections = [Detection("80", 0.99, 760., 330., 24. + 2 * i, ())] if i < 20 else []
    found += [(places.at(s.t), places.recent[-1][1]) for s in tracker.update(detections, i / HZ, 20.)]
  (place, now), = found
  assert place == "route--3, 1196" and now.startswith("route--4")


def test_places_without_video():
  places = tsrd.Places()
  places.add(1., "route", 0, 5)
  places.add_without_video(2.)
  places.add(3., "next", 0, 1)
  assert [places.at(t) for t in (1.1, 2.1, 3.)] == ["route--0, 5", "no video", "next--0, 1"]


def test_log_stays_small_and_never_raises(tmp_path):
  for i in range(10):
    (tmp_path / f"2026-01-0{i}.txt").write_bytes(b"x" * 100)
  SignLog(tmp_path, max_bytes=500).message("hello")
  files = sorted(f.name for f in tmp_path.glob("*.txt"))
  assert len(files) == 5 and files[0] == "2026-01-06.txt"
  (tmp_path / "file").write_text("")
  SignLog(tmp_path / "file" / "folder").message("no folder possible")


def test_runs_only_with_the_setting_and_the_files(mocker, tmp_path):
  params = Params()
  mocker.patch("openpilot.system.manager.process_config.tsr_models_present", lambda: tsr.models_present(tmp_path))
  params.remove(tsr.PARAM)
  assert tsr.get_mode(params) == Mode.off
  for name in tsr.MODEL_FILES:
    (tmp_path / name).touch()
  assert not traffic_sign_recognition(True, params, None)
  params.put(tsr.PARAM, 1, block=True)
  assert traffic_sign_recognition(True, params, None)
  should_run = {(name, started): managed_processes[name].should_run(started, params, None) for name in ("tsrd", "tsr_compiler") for started in (True, False)}
  assert should_run == {("tsrd", True): True, ("tsrd", False): False, ("tsr_compiler", True): False, ("tsr_compiler", False): True}
  (tmp_path / "text.onnx").unlink()
  assert not traffic_sign_recognition(True, params, None)


def test_model_json(tmp_path):
  info = {"classes": list(CLASSES), "supplementary": list(SUPPLEMENTARY), "characters": CHARACTERS, "threshold": 0.6}
  (tmp_path / "model.json").write_text(json.dumps(info))
  assert networks.read_info(tmp_path)["threshold"] == 0.6
  (tmp_path / "model.json").write_text(json.dumps(info | {"classes": list(CLASSES[::-1])}))
  with pytest.raises(networks.ModelError):
    networks.read_info(tmp_path)


@pytest.mark.parametrize("crashes,message", [({"text": 1}, None), ({"detector": 1}, None), ({"text": 2}, "text.onnx: RuntimeError: QCOM")])
def test_the_other_version_if_the_compiler_crashes(mocker, tmp_path, crashes, message):
  tried = []

  def compile_network(name, path, float16):
    tried.append((name, float16))
    if [n for n, _ in tried].count(name) <= crashes.get(name, 0):
      raise RuntimeError("QCOM Compilation Error")
    return name
  mocker.patch.multiple(networks, setup_tinygrad=lambda: None, read_info=lambda _: {}, fingerprint=lambda _: "key", compile_network=compile_network,
                        Networks=mocker.Mock(return_value=mocker.Mock(measure=dict)))
  mocker.patch("openpilot.sunnypilot.modeld_v2.helpers.write_bundle", lambda path, parts: open(path, "w").close())
  if message:
    with pytest.raises(networks.ModelError, match=message):
      networks.compile_networks(tmp_path, tmp_path / "out")
    assert not (tmp_path / "out" / "fingerprint").exists()
    return
  networks.compile_networks(tmp_path, tmp_path / "out")
  assert (tmp_path / "out" / "fingerprint").read_text() == "key"
  name, = crashes
  assert len(tried) == 5 and [f for n, f in tried if n == name] == ([False, True] if name == "text" else [True, False])


def test_a_failed_compile_isnt_repeated(mocker, tmp_path):
  mocker.patch.multiple(compiler, models_present=lambda: True, is_compiled=lambda: False, fingerprint=lambda: "a")
  queue = SimpleNamespace(get=lambda timeout: "ModelError: wrong")
  spawn = SimpleNamespace(Queue=lambda: queue, Process=mocker.Mock(return_value=mocker.Mock(exitcode=0)))
  failed: set = set()
  for _ in range(3):
    compiler.step(failed, SignLog(tmp_path), spawn)
  assert spawn.Process.call_count == 1 and "TSR disabled: ModelError: wrong" in next(tmp_path.glob("*.txt")).read_text()


def test_errors_dont_end_the_process(mocker, tmp_path):
  sleeps = []

  def sleep(seconds):
    sleeps.append(seconds)
    if len(sleeps) > tsrd.MAX_ERRORS:
      raise KeyboardInterrupt
  mocker.patch.object(tsrd.time, "sleep", sleep)
  mocker.patch.object(tsrd.os, "nice")
  mocker.patch.object(tsrd.os, "sched_setaffinity")
  recognize = mocker.patch.object(tsrd, "recognize", side_effect=RuntimeError("camera"))
  mocker.patch.object(tsrd, "SignLog", lambda: SignLog(tmp_path))
  with pytest.raises(KeyboardInterrupt):
    tsrd.main()
  assert recognize.call_count == tsrd.MAX_ERRORS and "TSR disabled" in next(tmp_path.glob("*.txt")).read_text()


def limit_sign(limit, kind="limit", **extra):
  return Sign(0., kind, limit, 1., 60., **extra)


@pytest.mark.parametrize("before,limit,map_limit,kph,plausible", [
  (0, 30, 120, 120, False), (120, 30, 0, 120, False), (0, 30, 0, 120, False), (120, 60, 120, 120, False),
  (120, 80, 120, 120, True), (0, 60, 100, 100, True), (100, 50, 100, 100, True), (0, 80, 145, 145, True),
  (120, 40, 120, 75, True),  # slowed down for the exit
  (60, 30, 120, 90, True),  # after a 60 the map is wrong
])
def test_plausibility(before, limit, map_limit, kph, plausible):
  p = Plausibility()
  if before:
    p.limit = before
  assert p.check(limit_sign(limit), map_limit, kph) == plausible


def test_plausibility_follows_the_steps_and_forgets():
  p = Plausibility()
  assert all(p.check(limit_sign(limit), 120, 115) for limit in (100, 80, 60))
  assert p.check(limit_sign(0, "end"), 120, 115)
  assert not p.check(limit_sign(60), 120, 115)  # nothing in between any more
  assert p.check(limit_sign(80), 120, 115) and p.check(limit_sign(60, second=True), 120, 115) and p.limit == 80
  p.drive(2100.)
  assert not p.check(limit_sign(50), 120, 115)


def test_length_and_plausibility_are_in_the_message():
  msg = to_message(limit_sign(30, supplementary=("length",)), 1, plausible=False)
  assert msg["has_length"] and msg["implausible"] and msg["length"] == UNREADABLE_LENGTH_M
  msg = to_message(limit_sign(80), 1)
  assert not msg["has_length"] and not msg["implausible"]


def roadworks_after(*steps, road="A 1", map_limit=120):
  """steps: a limit, "sign", "end", meters as a float, or (radians, road)"""
  r, log = Roadworks(), []
  r.drive(0., 0., road)
  for step in steps:
    if isinstance(step, float):
      log += [r.drive(10., 0., road) for _ in range(round(step / 10.))]
    elif isinstance(step, tuple):
      log.append(r.drive(0., *step))
    else:
      signs = {"sign": Sign(0., Roadworks.SIGN, 0, 0.9, 40.), "end": limit_sign(0, "end")}
      log.append(r.see(step if isinstance(step, Sign) else signs.get(step) or limit_sign(step), map_limit))
  return r.active, [line for line in log if line]


@pytest.mark.parametrize("steps,active,last", [
  (("sign", 400., 100, 300., 80, 4000., 60), True, "started: 100, before 120"),  # steps down, without the symbol
  (("sign", 1100., 80), False, "sign, 40px, 90%"),  # too far away
  ((80, 3000., 80), False, None),  # no roadworks sign
  ((80, 10., "sign"), True, "started: 80, before 120"),  # on one post, the limit comes first
  ((100, 500., "sign", 200., 80, 1000., 100), True, "started: 80, before 120"),  # the map knows the 120
  (("sign", 200., 80, 1000., 120), False, "ended: 120 as before"),
  (("sign", 200., 80, 1000., "end"), False, "ended: end sign"),
  (("sign", 200., 80, 5100.), False, "ended: no limit for 5 km"),
  (("sign", 200., 80, 3000., 80, 3000.), True, "started: 80, before 120"),  # repeated
  (("sign", 200., 80, (1., "Side road")), False, "ended: another road"),
  (("sign", 200., 80, (1., "A 1")), True, "started: 80, before 120"),  # only a bend
  (("sign", 200., 80, (0., "A 2")), True, "started: 80, before 120"),
  (("sign", 200., 120), False, "not started: 120, before 120"),
  (("sign", 200., limit_sign(80, supplementary=("wet",))), False, "sign, 40px, 90%"),
  (("sign", 200., limit_sign(60, trucks_only=True), limit_sign(40, other_lane=True)), False, "sign, 40px, 90%"),
])
def test_roadworks(steps, active, last):
  state, log = roadworks_after(*steps)
  assert state == active and (log[-1].endswith(last) if last else not log)


def test_roadworks_where_no_limit_is_known():
  assert roadworks_after("sign", 200., 80, 1000., 100, map_limit=0)[0]  # a higher one isn't the end, nobody knows what was before
  assert not roadworks_after("sign", 200., 80, 1000., "end", map_limit=0)[0]


def test_roadworks_from_pictures_to_the_message(tmp_path):
  sign, = drive_past(("warning_roadworks", 3., {}))
  roadworks, reporter = Roadworks(), tsrd.Reporter(SignLog(tmp_path))
  assert roadworks.see(sign, 100).startswith("roadworks sign, ")
  reporter.add(sign, 100., "route--3, 12", 100, 100)
  assert json.loads(reporter.message(100., 60., roadworks.active)) == {"v": 1, "ms": 60, "roadworks": False, "signs": []}  # not a limit
  roadworks.see(limit_sign(60), 100)
  assert json.loads(reporter.message(100., 60., roadworks.active))["roadworks"]

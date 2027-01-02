import json

import pytest
import zstandard

from opendbc.car.structs import car
from openpilot.cereal import messaging
from openpilot.common.params import Params
from openpilot.sunnypilot.drive_statistics import OFF, ON, OVERRIDE, statisticsd
from openpilot.sunnypilot.drive_statistics.link import Statistics
from openpilot.sunnypilot.drive_statistics.minute import read_minute
from openpilot.sunnypilot.drive_statistics.recordings import Recordings, add_up, drives, is_line, summarize
from openpilot.sunnypilot.local_link import Refused
from openpilot.system.manager.process_config import managed_processes

A, B = "00000001--0123456789", "00000002--0123456789"
WALL = 1_800_000_000.


def write_log(path, begin=100., seconds=60, v=20., gas=(), brake=(), off=(), alert=(), gps=True):
  """Each of them: from and to, in seconds of the minute"""
  def within(span, t):
    return bool(span) and span[0] <= t < span[1]
  out = []

  def add(t, kind, size=None):
    msg = messaging.new_message(kind, size) if size is not None else messaging.new_message(kind)
    msg.logMonoTime = int((begin + t) * 1e9)
    out.append(msg)
    return getattr(msg, kind)
  for i in range(seconds * 20):
    t = i / 20
    add(t, "qNarrowRoadEncodeIdx").timestampSof = int((begin + t) * 1e9)
    if i % 2 == 0:
      s = add(t, "selfdriveState")
      s.state = "disabled" if within(off, t) else "overriding" if within(gas, t) else "enabled"
      if within(alert, t):
        s.alertText1, s.alertText2, s.alertStatus = "Take Control", "", "critical"
      c = add(t, "carState")
      c.vEgo, c.gasPressed, c.brakePressed = v, within(gas, t), within(brake, t)
  g = add(5., "gpsLocationExternal")
  g.hasFix, g.unixTimestampMillis, g.latitude, g.longitude = gps, int((WALL + begin + 5.) * 1000), 12.345678, 98.765432
  path.parent.mkdir(parents=True, exist_ok=True)
  path.write_bytes(zstandard.compress(b"".join(m.to_bytes() for m in out)))


@pytest.fixture
def root(tmp_path):
  return tmp_path / "media" / "realdata"


@pytest.fixture
def evaluator(root, tmp_path):
  return statisticsd.Evaluator(str(root), tmp_path / "statistics", sleep=lambda s: None)


@pytest.fixture
def recordings(tmp_path):
  return Recordings(tmp_path / "statistics")


def minute(root, name, number):
  return root / f"{name}--{number}" / "qlog.zst"


def test_minute(tmp_path):
  log = tmp_path / "qlog.zst"
  write_log(log, gas=(10., 12.), brake=(30., 31.), off=(30., 40.), alert=(50., 52.))
  m = read_minute(log)
  assert m["length"] == 60. and m["dist"] == pytest.approx(1198, abs=1) and m["gps"] == pytest.approx(WALL, abs=.01)
  assert [s for _, s in m["states"]] == [ON, OVERRIDE, ON, OFF, ON]
  assert {k: len(v) for k, v in m["hands"].items()} == {"steer": 0, "gas": 1, "brake": 1}
  assert m["alerts"] == [[50., "critical", "Take Control"]]


def test_cut_off_log(tmp_path):
  log = tmp_path / "qlog.zst"
  write_log(log)
  log.write_bytes(log.read_bytes()[:-2000])
  assert 0 < read_minute(log)["length"] < 60.


def test_recording(root, evaluator, recordings):
  write_log(minute(root, A, 0), 100., gas=(58., 60.))
  write_log(minute(root, A, 1), 160., gas=(0., 2.), off=(20., 60.))
  assert evaluator.step() and not evaluator.step()
  line = recordings.lines()[A]
  assert line["minutes"] == 2 and line["length"] == 120. and line["start"] == WALL + 100 and line["timed"]
  assert line["overrides"]["gas"][0] == 1  # one, over the end of the minute
  assert line["engaged_s"] + line["override_s"] == pytest.approx(80, abs=.2) and line["off_s"] == pytest.approx(40, abs=.2) and line["disengages"] == 1
  assert sum(line["meters"]) == pytest.approx(line["dist"], abs=2) and line["top"] == 72
  assert is_line(line) and not list((recordings.file.parent / "open").iterdir())


def test_no_places(root, evaluator, recordings):
  write_log(minute(root, A, 0))
  evaluator.step()
  assert "12.34" not in recordings.file.read_text() and "98.76" not in recordings.file.read_text() and len(recordings.file.read_text()) < 600


def test_stays_after_the_deleter(root, evaluator, recordings):
  write_log(minute(root, A, 0))
  write_log(minute(root, A, 1), 160.)
  evaluator.step()
  minute(root, A, 0).unlink()
  assert not evaluator.step() and recordings.lines()[A]["minutes"] == 2


def test_interrupted(root, evaluator, recordings, mocker):
  """The car is started while the second minute is read, and then the first one is deleted"""
  write_log(minute(root, A, 0))
  write_log(minute(root, A, 1), 160.)
  read = mocker.patch.object(statisticsd, "read_minute", side_effect=[read_minute(minute(root, A, 0)), KeyboardInterrupt])
  with pytest.raises(KeyboardInterrupt):
    evaluator.step()
  assert recordings.lines() == {}
  read.side_effect = read_minute
  minute(root, A, 0).unlink()
  assert evaluator.step() and recordings.lines()[A]["minutes"] == 2


def test_unreadable_log(root, evaluator, recordings):
  write_log(minute(root, A, 0))
  for name, number in ((A, 1), (B, 0)):
    minute(root, name, number).parent.mkdir(parents=True)
    minute(root, name, number).write_bytes(b"nothing")
  assert evaluator.step() and evaluator.step() and not evaluator.step()  # not again and again
  assert list(recordings.lines()) == [A] and recordings.lines()[A]["minutes"] == 1


def test_a_log_that_crashes(root, evaluator, mocker):
  write_log(minute(root, A, 0))
  read = mocker.patch.object(statisticsd, "read_minute", side_effect=KeyboardInterrupt)
  for _ in range(2):
    with pytest.raises(KeyboardInterrupt):
      evaluator.step()
  assert evaluator.step() and read.call_count == 2 and not evaluator.step()


def test_kept_logs(root, evaluator, recordings):
  """The uploader keeps the small logs of minutes that were deleted before they were sent"""
  write_log(root.parent / "local_connect_logs" / f"{A}--0")
  write_log(minute(root, A, 1), 160.)
  evaluator.step()
  assert recordings.lines()[A]["minutes"] == 2


def line_of(name, begin=100., minutes=1, gps=WALL, dist=1000.):
  m = {"mono": begin, "gps": gps, "clock": None, "length": 60., "dist": dist, "speed": [], "states": [[0., ON]], "hands": {}, "alerts": []}
  return summarize(name, [m | {"mono": begin + 60. * i} for i in range(minutes)], WALL)


def test_power_loss_while_writing(recordings):
  recordings.add([line_of(A)])
  with open(recordings.file, "a") as f:
    f.write('{"name":"00000')
  recordings.add([line_of(B)])
  assert sorted(recordings.lines()) == [A, B]


def test_each_recording_counts_once(recordings):
  recordings.add([line_of(A, minutes=3), line_of(A, minutes=2), line_of(A, minutes=3)])
  assert recordings.lines()[A]["minutes"] == 3 and add_up(list(recordings.lines().values()))["dist"] == 3000


@pytest.mark.parametrize("gap,count", [(1., 1), (600., 1), (5400., 1), (5402., 2)])
def test_interruptions(gap, count):
  assert len(drives([line_of(A), line_of(B, 160. + gap)])) == count


def test_standing_around_doesnt_count():
  total = add_up([line_of(A), line_of(B, 90_000., dist=50.)])
  assert total["drives"] == 1 and total["length"] == 60.


def test_switched_off_in_between():
  """The time since it was switched on starts again each time"""
  first, second, third = line_of(A, 5000.), line_of(B, 50., gps=WALL + 5500.), line_of("00000003--0123456789", 40., gps=WALL + 6000.)
  assert len(drives([first, second, third])) == 1


def test_is_line():
  good = line_of(A)
  assert is_line(json.loads(json.dumps(good)))
  changed = ({"more": 1}, {"name": "../x"}, {"dist": "1"}, {"dist": float("nan")}, {"dist": True}, {"minutes": 0}, {"minutes": 1.5},
             {"meters": [1, 2]}, {"overrides": {}}, {"gps": "x"}, {"timed": 1})
  for bad in (None, {}, *(good | c for c in changed)):
    assert not is_line(bad)


def test_lines_from_the_server(root, recordings):
  write_log(minute(root, B, 0))  # not evaluated yet
  recordings.add([line_of(A, minutes=2)])
  statistics = Statistics(recordings, str(root))
  state = statistics.state(0.)
  assert state["known"] == {A: 2, B: None} and state["waiting"] == 1 and state["totals"]["drives"] == 1
  statistics.add([line_of(A, minutes=1), line_of(B, minutes=5)])
  assert statistics.state(1.)["known"] == {A: 2, B: None}
  statistics.add([line_of(A, minutes=4), line_of("00000000--0123456789")])
  assert statistics.state(2.)["known"] == {A: 4, "00000000--0123456789": 1, B: None}
  for bad in (None, [{}], [line_of(A), 3]):
    with pytest.raises(Refused):
      statistics.add(bad)


def test_process():
  process = managed_processes["statisticsd"]
  assert [process.should_run(started, Params(), car.CarParams()) for started in (True, False)] == [False, True]

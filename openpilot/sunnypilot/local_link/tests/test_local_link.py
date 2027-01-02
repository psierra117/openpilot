import json
import os
import re

import pytest

from openpilot.common.params import ParamKeyFlag, Params
from openpilot.sunnypilot.drive_statistics.link import Statistics
from openpilot.sunnypilot.drive_statistics.recordings import Recordings
from openpilot.sunnypilot.junctions import PARAM as SIGNS_PARAM
from openpilot.sunnypilot.local_connect.client import ServerError, WrongServer
from openpilot.sunnypilot.local_link import KEPT_BACK, PARAM, Refused, backup, link
from openpilot.sunnypilot.local_link.maps import Maps
from openpilot.sunnypilot.local_link.settings import Settings, allowed
from openpilot.sunnypilot.secure_areas import PARAM as AREAS_PARAM, STATUS_PARAM
from openpilot.sunnypilot.secure_areas.update_areas import DEFAULT_BOX, reload_file, save
from openpilot.sunnypilot.sunnylink.athena.params_guard import BLOCKED_PARAMS
from openpilot.system.manager.process_config import managed_processes

HEADER = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
HOME = HEADER + "wlan0 00000000 0100000A 0003 0 0 600 00000000 0 0 0\nwlan0 0000000A 00000000 0001 0 0 600 00FFFFFF 0 0 0\n"
PAIRING = {"address": "10.0.0.10", "cert": "", "key": "00"}
TOGGLE, CONFIRMED, NUMBER = "QuietMode", "Mads", "MaxTimeOffroad"


@pytest.fixture
def params():
  p = Params()
  for key in p.all_keys():
    p.remove(key)
  p.put_bool("IsOffroad", True, block=True)
  return p


@pytest.fixture
def settings(params):
  s = Settings(params)
  s.local.refresh()
  return s


def shown(settings):
  settings.local.refresh()
  return {item["key"]: item for group in settings.page() for section in group["sections"] for item in section["items"]}


# *** settings ***

def test_what_the_page_gets(settings):
  items = shown(settings)
  assert items[TOGGLE]["toggle"] and items[TOGGLE]["value"] is False and items[TOGGLE]["enabled"] and not items[TOGGLE]["confirm"]
  assert items[CONFIRMED]["confirm"]
  assert all(len(i["choices"]) > 1 and {"value", "label"} <= i["choices"][0].keys() for i in items.values() if not i["toggle"])
  assert json.dumps(settings.page()).isascii()
  assert len(json.dumps(settings.page())) < 300_000


def test_what_stays_on_the_device(settings):
  known = {k.decode() for k in settings.local.params.all_keys()}
  assert KEPT_BACK <= known | {"LocalLink"}
  for key in KEPT_BACK | {"AdbEnabled", "GithubSshKeys", "GithubUsername", "BluetoothAllowed", "LocalConnectPairing", "DoReboot", "DoUninstall"}:
    assert not allowed(key) and key not in settings.items and key not in backup.current(settings.local.params)
    with pytest.raises(Refused, match="unknown"):
      settings.set(key, True)
  assert PARAM in BLOCKED_PARAMS and PARAM not in {k.decode() for k in settings.local.params.all_keys(ParamKeyFlag.BACKUP)}


@pytest.mark.parametrize("value", ["true", "false", 1, 0, None, [], {}])
def test_only_real_switches(params, settings, value):
  with pytest.raises(Refused, match="value"):
    settings.set(TOGGLE, value)
  assert params.get(TOGGLE) in (None, False)


def test_set(params, settings):
  settings.set(TOGGLE, True)
  assert params.get_bool(TOGGLE) and shown(settings)[TOGGLE]["label"] == "On"
  item = shown(settings)[NUMBER]
  settings.set(NUMBER, float(item["choices"][1]["value"]))  # as JavaScript may send it
  assert params.get(NUMBER) == item["choices"][1]["value"] and type(params.get(NUMBER)) is int
  for wrong in (item["choices"][-1]["value"] + 1, -5, "1", True):
    with pytest.raises(Refused, match="value"):
      settings.set(NUMBER, wrong)


def test_every_shown_value_can_be_set(params, settings):
  for key, item in shown(settings).items():
    for choice in item.get("choices", [{"value": True}, {"value": False}]):
      if choice.get("off") or not shown(settings).get(key, {}).get("enabled"):
        continue
      settings.set(key, json.loads(json.dumps(choice["value"])))
      assert shown(settings)[key]["value"] == choice["value"] or choice["value"] == "", key


def test_nothing_changes_while_driving(params, settings):
  params.put_bool("IsOffroad", False, block=True)
  with pytest.raises(Refused, match="driving"):
    settings.set(TOGGLE, True)
  values = backup.current(params)
  with pytest.raises(Refused, match="driving"):
    backup.restore(params, settings, values | {TOGGLE: True}, backup.digest(values))
  assert not params.get_bool(TOGGLE)


# *** backup ***

def test_backup_and_restore(params, settings):
  params.put_bool(TOGGLE, True, block=True)
  params.put("CameraOffset", 0.123, block=True)
  params.put("CarPlatformBundle", {"name": "x"}, block=True)
  made = json.loads(json.dumps(backup.make(params, settings)))
  assert made["values"][TOGGLE] is True and made["values"]["RainbowMode"] is None and made["names"][TOGGLE]["label"] == "On"
  assert not backup.NOT_SETTINGS & made["values"].keys()

  params.put_bool(TOGGLE, False, block=True)
  params.put_bool("RainbowMode", True, block=True)
  params.put("CameraOffset", 0.1, block=True)
  before = backup.digest(backup.current(params))
  assert before != made["digest"]
  with pytest.raises(Refused, match="changed"):
    backup.restore(params, settings, made["values"], made["digest"])
  done = backup.restore(params, settings, made["values"] | {"FromAnotherVersion": 1, "SshEnabled": True, NUMBER: "many"}, before)
  assert done == {"changed": 3, "skipped": ["FromAnotherVersion", NUMBER, "SshEnabled"]}
  assert backup.digest(backup.current(params)) == made["digest"] and params.get("RainbowMode") is None


def test_nothing_is_written_if_all_of_it_is_wrong(params, settings):
  digest = backup.digest(backup.current(params))
  for values in ({}, None, [1], {TOGGLE: "yes"}, {TOGGLE: 1}, {"Nothing": 1}):
    with pytest.raises(Refused, match="value"):
      backup.restore(params, settings, values, digest)
  assert backup.digest(backup.current(params)) == digest


# *** maps ***

class CountingMaps(Maps):
  """Without the internet"""
  def __init__(self, params, folder):
    self.asked: list[str] = []
    super().__init__(params, params, folder / "areas" / "areas.npz", folder / "signs" / "signs.npz", self._answer, folder / "maps.json")

  def _answer(self, country, state):
    self.asked.append(country)
    return 1_800_000_000.


@pytest.fixture
def maps(params, tmp_path):
  return CountingMaps(params, tmp_path)


def test_maps(params, maps):
  state = maps.state(0.)
  assert state["mapd"]["region"] == "" and state["mapd"]["loaded"] is None and "count" not in state["areas"]
  for what in ("mapd", "areas", "signs"):
    with pytest.raises(Refused, match="region"):
      maps.reload(what)
  maps.ask_server(0.)
  assert maps.asked == []

  params.put("OsmLocationName", "DE", block=True)
  params.put("OsmLocationTitle", "Germany", block=True)
  params.put("OsmDownloadedDate", "1790000000.5", block=True)
  maps.ask_server(0.)
  assert maps._thread is not None
  maps._thread.join()
  maps.ask_server(10.)  # not every few seconds
  state = maps.state(0.)["mapd"]
  assert maps.asked == ["DE"] and (state["region"], state["loaded"], state["published"], state["busy"]) == ("Germany", 1_790_000_000, 1_800_000_000, False)

  maps.reload("mapd")
  assert params.get_bool("OsmDbUpdatesCheck") and maps.state(0.)["mapd"]["busy"]
  with pytest.raises(Refused, match="busy"):
    maps.reload("mapd")
  params.put_bool("OsmDbUpdatesCheck", False, block=True)
  params.put("OSMDownloadProgress", {"total_files": 10, "downloaded_files": 4}, block=True)
  assert maps.state(0.)["mapd"]["failed"]
  with pytest.raises(Refused, match="unknown"):
    maps.reload("../x")


def test_a_map_only_counts_as_complete_if_it_was_seen(params, maps):
  def complete(clock):
    return maps.state(clock)["mapd"]["complete"]
  params.put("OsmLocationName", "DE", block=True)
  params.put("OsmDownloadedDate", "1790000000.5", block=True)
  assert not complete(0.)  # an older one, nobody knows
  params.put("OSMDownloadProgress", {"total_files": 10, "downloaded_files": 10}, block=True)
  assert not complete(1.) and not complete(2.) and complete(4.)
  params.remove("OSMDownloadProgress")  # a restart
  assert complete(5.)
  params.put("OsmDownloadedDate", "1790000100.5", block=True)
  params.put("OSMDownloadProgress", {"total_files": 10, "downloaded_files": 10}, block=True)
  assert not complete(6.)  # what the last one left
  params.put("OSMDownloadProgress", {"total_files": 10, "downloaded_files": 3}, block=True)
  assert not complete(9.) and maps.state(9.)["mapd"]["failed"]
  params.remove("OSMDownloadProgress")
  assert not complete(20.) and not complete(30.)


def test_areas_and_signs(params, maps, tmp_path):
  params.put("OsmLocationName", "DE", block=True)
  file = tmp_path / "areas" / "areas.npz"
  save(file, [[50., 10.], [50., 10.1], [50.1, 10.]], [0], DEFAULT_BOX, "DE, AT, CH")
  for what, param in (("areas", AREAS_PARAM), ("signs", SIGNS_PARAM)):
    with pytest.raises(Refused, match="off"):
      maps.reload(what)
    params.put_bool(param, True, block=True)
    maps.reload(what)
  assert reload_file(file).is_file() and (tmp_path / "signs" / "reload").is_file()
  params.put(STATUS_PARAM, "Jan 01, 2027: update failed", block=True)
  state = maps.state(0.)
  assert state["areas"]["count"] == 1 and state["areas"]["region"] == "DE, AT, CH" and state["areas"]["failed"] and state["areas"]["on"]
  assert "50." not in json.dumps(state)  # no places
  file.write_bytes(b"broken")
  assert "count" not in maps.state(0.)["areas"]


# *** the process ***

class Server:
  """Stands in for the client, and asks it with the real process"""
  def __init__(self, params, maps, statistics, routes):
    self.got: list[dict] = []
    self.answer: dict = {}
    self.error: Exception | None = None
    self.closed, self.routes = 0, routes
    self.process = link.Link(params, params, lambda pairing: self, str(routes), lambda p: None, maps, statistics)

  def step(self, online=True):
    return self.process.step(online, {"free": 1}, 0.)

  def link(self, message):
    if self.error is not None:
      raise self.error
    self.got.append(json.loads(json.dumps(message)))
    answer, self.answer = self.answer, {}
    return answer

  def close(self):
    self.closed += 1


@pytest.fixture
def server(params, maps, tmp_path):
  routes = tmp_path / "routes"
  routes.write_text(HOME)
  params.put("LocalConnectPairing", PAIRING, block=True)
  return Server(params, maps, Statistics(Recordings(tmp_path / "statistics"), str(tmp_path / "realdata")), routes)


def order(server, **what):
  server.answer = {"orders": [{"id": "1", **what}]}
  assert server.step() == 0.
  server.step()
  return server.got[-1]["answers"]


def test_sends_only_what_changed(params, server):
  assert server.step() == link.POLL_S
  assert server.got[0].keys() == {"about", "answers", "settings", "backup", "maps", "stats"} and not server.got[0]["about"]["tsr"]
  server.step()
  assert server.got[1].keys() == {"about", "answers"}
  params.put_bool(TOGGLE, True, block=True)
  server.answer = {"want": ["maps"], "wait": 0}
  assert server.step() == 0.
  assert server.got[2].keys() == {"about", "answers", "settings", "backup"}
  server.answer = {"wait": 0}
  assert server.step() == link.MIN_POLL_S
  assert server.got[3].keys() == {"about", "answers", "maps"}
  key = PAIRING["key"]
  assert not re.search(r"dongle|serial|vin\b|ssid", json.dumps(server.got).lower()) and f'"{key}"' not in json.dumps(server.got)


def test_orders(params, server):
  assert order(server, do="set", key=TOGGLE, value=True) == [{"id": "1", "ok": True}]
  assert params.get_bool(TOGGLE) and any(i["key"] == TOGGLE and i["value"] for g in server.got[-1]["settings"] for s in g["sections"] for i in s["items"])
  server.step()
  assert server.got[-1]["answers"] == []  # only once
  assert order(server, do="set", key=TOGGLE, value="on") == [{"id": "1", "ok": False, "error": "value"}]
  assert order(server, do="set", key="SshEnabled", value=True) == [{"id": "1", "ok": False, "error": "unknown"}]
  assert order(server, do="reboot") == order(server, do="network") == [{"id": "1", "ok": False, "error": "unknown"}]
  params.put_bool("IsOffroad", False, block=True)
  assert order(server, do="set", key=TOGGLE, value=False) == [{"id": "1", "ok": False, "error": "driving"}]
  assert params.get_bool(TOGGLE)
  for odd in (None, 3, {"do": "set"}, {"id": 5}):
    server.answer = {"orders": [odd]}
    server.step()


def test_an_answer_isnt_lost(server):
  server.answer = {"orders": [{"id": "7", "do": "set", "key": TOGGLE, "value": True}]}
  server.step()
  server.error = OSError()
  assert server.step() == link.AWAY_S
  server.error = None
  server.step()
  assert server.got[-1]["answers"] == [{"id": "7", "ok": True}] and "settings" in server.got[-1]  # all of it: it may have been restarted


def test_only_at_home(params, server):
  server.step(online=False)
  server.routes.write_text(HEADER)
  server.step()
  params.remove("LocalConnectPairing")
  server.routes.write_text(HOME)
  server.step()
  assert server.got == []


@pytest.mark.parametrize("error,wait", [(ServerError(404), link.OLD_SERVER_S), (ServerError(403), link.AWAY_S), (WrongServer(), link.AWAY_S)])
def test_server_problems(server, error, wait):
  server.error = error
  assert server.step() == wait and server.closed


def test_process(params):
  def runs():
    return [managed_processes["local_link"].should_run(started, params, None) for started in (True, False)]
  params.put("ConnectService", 1, block=True)
  assert runs() == [False, False]  # off by default
  params.put_bool(PARAM, True, block=True)
  assert runs() == [False, True]
  params.put("ConnectService", 0, block=True)
  assert runs() == [False, False]


def test_tsr_only_where_it_is(params, mocker):
  mocker.patch.object(link, "TSR", "openpilot.sunnypilot.nothing.link")
  assert link.find_tsr(params) is None
  assert os.path.isdir(os.path.join(os.path.dirname(link.__file__), "..", "tsr")) == (link.importlib.util.find_spec("openpilot.sunnypilot.tsr") is not None)

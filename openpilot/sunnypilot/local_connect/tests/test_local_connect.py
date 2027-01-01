import json
import os
import shutil
from pathlib import Path

import pytest

from openpilot.common.params import Params
from openpilot.sunnypilot.local_connect import Service, comma_connect_chosen, get_service, held_back, hold_back, migrate
from openpilot.sunnypilot.local_connect import client, local_uploader
from openpilot.sunnypilot.local_connect.client import ServerError, WrongServer, directly_connected, find_servers, hosts_at_home, pairing_code, parse_address
from openpilot.sunnypilot.local_connect.local_uploader import LocalUploader, unsent
from openpilot.sunnypilot.sunnylink.athena.params_guard import BLOCKED_PARAMS, is_local_param
from openpilot.system.loggerd.uploader import Uploader
from openpilot.system.manager.process_config import managed_processes

HEADER = "Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n"
HOME = HEADER + "wlan0 00000000 0100000A 0003 0 0 600 00000000 0 0 0\nwlan0 0000000A 00000000 0001 0 0 600 00FFFFFF 0 0 0\n"
ADDRESS, NEW = "10.0.0.10", "10.0.0.20"
NOW = 2e9


@pytest.fixture
def params():
  p = Params()
  for key in ("ConnectService", "CommaConnectEnabled", "CommaConnectPaused", "LocalConnectAddress", "LocalConnectPairing",
              "LocalConnectCandidate", "ConnectSyncStatus", "ConnectPairingStatus", "ConnectPairNewServer", "PrimeType"):
    p.remove(key)
  return p


def make(root, *files, age=1000.):
  for file in files:
    path = root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 10)
    os.utime(path, (NOW - age, NOW - age))


def comma_files(root):
  uploader = Uploader("dongle", str(root))
  return sorted(key for _, key, _ in uploader.list_upload_files(False))


@pytest.mark.parametrize("old,service", [(None, Service.comma), (True, Service.comma), (False, Service.off)])
def test_old_setting_is_kept(params, old, service):
  if old is not None:
    params.put_bool("CommaConnectEnabled", old, block=True)
  assert get_service(params) == service
  migrate(params)
  assert params.get("ConnectService") == service
  params.put("ConnectService", 1, block=True)
  migrate(params)
  assert get_service(params) == Service.local


def test_unknown_service_uploads_nothing(params):
  params.put("ConnectService", 7, block=True)
  assert get_service(params) == Service.off


def test_processes(params):
  for service in Service:
    params.put("ConnectService", int(service), block=True)
    params.put_bool("OnroadUploads", True, block=True)
    runs = {name: [managed_processes[name].should_run(started, params, None) for started in (True, False)] for name in ("uploader", "local_uploader")}
    assert runs["uploader"] == [service == Service.comma] * 2
    assert runs["local_uploader"] == [False, service == Service.local]  # never while driving


@pytest.mark.parametrize("service", [Service.local, Service.off])
def test_drives_are_held_back_from_comma(params, tmp_path, service):
  make(tmp_path, "00000001--a--0/qlog.zst", "boot/1.zst")
  params.put("ConnectService", int(service), block=True)
  assert not comma_connect_chosen(params)
  assert not params.get_bool("CommaConnectEnabled")  # for an older version
  make(tmp_path, "00000002--a--0/qlog.zst", "00000002--a--1/rlog.zst.lock", "boot/2.zst")

  params.put("ConnectService", 0, block=True)
  hold_back(params, str(tmp_path))
  assert comma_connect_chosen(params) and params.get_bool("CommaConnectEnabled")
  (tmp_path / "00000002--a--1/rlog.zst.lock").unlink()
  make(tmp_path, "00000002--a--1/qlog.zst", "00000003--a--0/qlog.zst", "boot/3.zst")  # the first one was switched in between
  assert comma_files(tmp_path) == ["00000003--a--0/qlog.zst", "boot/3.zst"]
  hold_back(params, str(tmp_path))  # the next start
  assert comma_files(tmp_path) == ["00000003--a--0/qlog.zst", "boot/3.zst"]


def test_nothing_is_held_back_with_comma_connect(params, tmp_path):
  make(tmp_path, "00000001--a--0/qlog.zst")
  params.put("ConnectService", 0, block=True)
  assert comma_connect_chosen(params)
  hold_back(params, str(tmp_path))
  assert comma_files(tmp_path) == ["00000001--a--0/qlog.zst"]


def test_hold_back_goes_on_after_an_error(params, tmp_path, monkeypatch):
  make(tmp_path, *(f"0000000{i}--a--0/qlog.zst" for i in range(4)))
  params.put("ConnectService", 2, block=True)
  comma_connect_chosen(params)
  import openpilot.sunnypilot.local_connect as module
  real, calls = module.setxattr, []

  def broken(*args):
    calls.append(args)
    if len(calls) == 2:
      raise OSError(5, "broken")
    real(*args)
  monkeypatch.setattr(module, "setxattr", broken)
  with pytest.raises(OSError):
    hold_back(params, str(tmp_path))
  assert params.get_bool("CommaConnectPaused")
  hold_back(params, str(tmp_path))
  assert all(held_back(str(p)) for p in tmp_path.iterdir()) and not params.get_bool("CommaConnectPaused")


@pytest.mark.parametrize("text,result", [
  ("10.0.0.10", ("10.0.0.10", 8448)), (" 10.0.0.10:9000 ", ("10.0.0.10", 9000)), ("", None), ("nas", None), ("10.0.0", None), ("8.8.8.8", None),
  ("127.0.0.1", None), ("169.254.1.1", None), ("10.0.0.10:0", None), ("10.0.0.10:x", None), ("0.0.0.0", None),
])
def test_address(text, result):
  assert parse_address(text) == result


@pytest.mark.parametrize("routes,at_home", [
  (HOME, True),
  (HEADER + "wlan0 00000000 0100000A 0003 0 0 600 00000000 0 0 0\n", False),  # behind the gateway
  (HOME.replace("wlan0", "wwan0"), False),
  (HOME + "tun0 0A00000A 00000000 0005 0 0 0 FFFFFFFF 0 0 0\n", False),  # a VPN
  (HEADER, False),
])
def test_only_in_the_own_network(routes, at_home):
  assert directly_connected(ADDRESS, routes) is at_home


def test_order(tmp_path):
  names = ("fcamera.hevc", "qcamera.ts", "rlog.zst", "qlog.zst")
  make(tmp_path, *(f"{seg}/{n}" for seg in ("00000002--b--0", "00000001--z--10", "00000001--z--2") for n in names), "boot/1.zst")
  found = [f"{folder}/{name}" for folder, name, _ in unsent(str(tmp_path), NOW)]
  drive = ["qlog.zst", "rlog.zst", "qcamera.ts", "fcamera.hevc"]
  assert found == [f"{seg}/{n}" for seg in ("00000001--z--2", "00000001--z--10", "00000002--b--0") for n in drive] + ["boot/1.zst"]


def test_unfinished_files_wait(tmp_path):
  make(tmp_path, "00000001--a--0/qlog.zst", "00000001--a--1/qlog.zst")
  make(tmp_path, "00000001--a--0/rlog.lock", age=30.)
  make(tmp_path, "00000001--a--1/rlog.zst", age=10.)
  assert [(f, n) for f, n, _ in unsent(str(tmp_path), NOW)] == [("00000001--a--1", "qlog.zst")]
  assert len(list(unsent(str(tmp_path), NOW + 600.))) == 3  # the lock is left over, and it is not sent itself


class FakeClient:
  confirmed, error, sent, marked, servers, left = True, None, [], [], [], []

  def __init__(self, pairing):
    self.pairing = pairing

  def close(self):
    pass

  def pair(self):
    if isinstance(self.error, WrongServer):
      raise self.error
    return self.confirmed if isinstance(self.confirmed, bool) else self.pairing["address"] in self.confirmed

  def bookmark(self, folder):
    self.marked.append(folder)

  def progress(self, files, size):
    self.left.append((files, size))

  def upload(self, folder, name, path):
    if self.error is not None:
      raise self.error
    self.sent.append(f"{folder}/{name}")
    self.servers.append(self.pairing["address"])


@pytest.fixture
def uploader(params, tmp_path, monkeypatch):
  monkeypatch.setattr(FakeClient, "sent", [])
  monkeypatch.setattr(FakeClient, "marked", [])
  monkeypatch.setattr(FakeClient, "servers", [])
  monkeypatch.setattr(FakeClient, "left", [])
  monkeypatch.setattr(local_uploader, "pairing_code", lambda p: "1234 5678")
  (tmp_path / "routes").write_text(HOME)
  root = tmp_path / "drives"
  make(root, "00000001--a--0/qlog.zst", "00000001--a--0/rlog.zst")
  params.put("LocalConnectAddress", ADDRESS, block=True)  # as an older version left it
  made: list[str] = []
  open_servers: list[str] = []

  def pairing(address):
    made.append(address)
    return {"address": address, "cert": "c", "key": f"{len(made):064x}"}
  u = LocalUploader(params, str(root), FakeClient, pairing, str(tmp_path / "routes"), lambda routes: list(open_servers))
  u.made, u.open_servers = made, open_servers  # ty: ignore[missing-attribute]
  return u


def status(params):
  return params.get("ConnectSyncStatus")


def pairing_status(params):
  return params.get("ConnectPairingStatus")


def test_sends_everything_once(uploader, params):
  assert uploader.step(True, False, NOW) == 0.
  assert status(params) == "2 files left"
  uploader.step(True, False, NOW)
  assert uploader.step(True, False, NOW) > 0. and status(params) == "All drives sent"
  assert FakeClient.sent == ["00000001--a--0/qlog.zst", "00000001--a--0/rlog.zst"]


def test_tells_what_is_left(uploader, tmp_path):
  (tmp_path / "drives/00000001--a--0/qlog.zst").write_bytes(b"12345")
  os.utime(tmp_path / "drives/00000001--a--0/qlog.zst", (NOW - 1000, NOW - 1000))
  rest = (tmp_path / "drives/00000001--a--0/rlog.zst").stat().st_size
  for _ in range(3):
    uploader.step(True, False, NOW)
  assert FakeClient.left == [(2, 5 + rest), (1, rest), (0, 0)]


@pytest.mark.parametrize("status", [404, 400])
def test_an_older_server_is_asked_for_progress_only_once(monkeypatch, status):
  asked = []

  def refuse(self, method, path, *args):
    asked.append(path)
    raise ServerError(status)
  monkeypatch.setattr(client.Client, "_request", refuse)
  monkeypatch.setattr(client.ssl.SSLContext, "load_verify_locations", lambda *args, **kwargs: None)
  c = client.Client({"address": ADDRESS, "cert": "", "key": "0" * 64})
  c.progress(2, 10)
  c.progress(1, 5)
  assert len(asked) == 1


@pytest.mark.parametrize("service, comma_paired, server_paired, text", [
  (Service.comma, False, True, "comma connect"), (Service.comma, True, False, ""),
  (Service.local, False, True, ""), (Service.local, True, False, "local connect server"), (Service.off, False, False, "")])
def test_reminder_to_pair(params, monkeypatch, service, comma_paired, server_paired, text):
  from openpilot.selfdrive.ui.lib import prime_state
  shown = []
  monkeypatch.setattr(prime_state, "set_offroad_alert", lambda name, on, extra: shown.append((name, on, extra)))
  params.put("PrimeType", 0 if comma_paired else -1, block=True)
  params.put("ConnectService", int(service), block=True)
  if server_paired:
    params.put("LocalConnectPairing", {"address": ADDRESS, "cert": "c", "key": "k"}, block=True)
  state = prime_state.PrimeState()
  (name, on, extra), = shown
  assert name == "Offroad_Pairing" and on == bool(text) and text in extra
  params.put("ConnectService", int(Service.off), block=True)  # chosen later
  state._remind_of_pairing()
  assert not shown[-1][1]


@pytest.mark.parametrize("wifi,metered,routes", [(False, False, HOME), (True, True, HOME), (True, False, HEADER)])
def test_nothing_away_from_home(uploader, params, tmp_path, wifi, metered, routes):
  (tmp_path / "routes").write_text(routes)
  uploader.step(wifi, metered, NOW)
  assert not uploader.made and not FakeClient.sent and pairing_status(params) == "Not in home Wi-Fi"
  params.put("LocalConnectPairing", {"address": ADDRESS, "cert": "c", "key": "0"}, block=True)
  params.remove("LocalConnectAddress")
  params.put_bool("ConnectPairNewServer", True, block=True)
  uploader.open_servers.append(NEW)
  uploader.step(wifi, metered, NOW)
  assert not FakeClient.sent and status(params) == "Not in home Wi-Fi"
  assert not uploader.made or routes == HEADER


def test_waits_for_the_confirmation(uploader, params, monkeypatch):
  monkeypatch.setattr(FakeClient, "confirmed", False)
  uploader.step(True, False, NOW)
  assert pairing_status(params) == "Code 1234 5678" and not FakeClient.sent and status(params) == "Not paired"
  monkeypatch.setattr(FakeClient, "confirmed", True)
  uploader.step(True, False, NOW + 5)
  assert pairing_status(params) == "Paired" and params.get("LocalConnectCandidate") is None
  assert len(FakeClient.sent) == 1 and len(uploader.made) == 1


def test_never_pairs_with_another_server_by_itself(uploader, params, monkeypatch):
  uploader.step(True, False, NOW)
  uploader._forget_client()
  monkeypatch.setattr(FakeClient, "error", WrongServer())
  for _ in range(3):
    uploader.step(True, False, NOW)
  assert len(uploader.made) == 1 and status(params) == "Wrong server"
  params.put("LocalConnectCandidate", {"address": ADDRESS}, block=True)  # that's what entering it does
  monkeypatch.setattr(FakeClient, "error", None)
  uploader.step(True, False, NOW + 40)
  assert len(uploader.made) == 2 and len(FakeClient.sent) == 2


@pytest.mark.parametrize("error,text", [(ServerError(507), "Server is full"), (ServerError(403), "Refused by server"), (OSError(), "Server not found")])
def test_errors_keep_the_file(uploader, params, monkeypatch, error, text):
  uploader.step(False, False, NOW)
  params.put("LocalConnectPairing", {"address": ADDRESS, "cert": "c", "key": "0"}, block=True)
  monkeypatch.setattr(FakeClient, "error", error)
  assert uploader.step(True, False, NOW) > 0. and status(params) == text
  monkeypatch.setattr(FakeClient, "error", None)
  uploader.step(True, False, NOW)
  assert FakeClient.sent == ["00000001--a--0/qlog.zst"]


def test_a_refused_file_does_not_block_the_others(uploader, params, monkeypatch):
  monkeypatch.setattr(FakeClient, "error", ServerError(422))
  uploader.step(True, False, NOW)
  monkeypatch.setattr(FakeClient, "error", None)
  uploader.step(True, False, NOW)
  uploader.step(True, False, NOW)
  assert status(params) == "1 file refused"  # not that everything was sent
  uploader.step(True, False, NOW + 601.)
  assert FakeClient.sent == ["00000001--a--0/rlog.zst", "00000001--a--0/qlog.zst"]


def test_address_and_key_stay_on_the_device():
  from openpilot.common.params import ParamKeyFlag
  backup = {k.decode() for k in Params().all_keys(ParamKeyFlag.BACKUP)}
  not_logged = {k.decode() for k in Params().all_keys(0x20)}  # DONT_LOG
  for key in ("LocalConnectAddress", "LocalConnectPairing", "LocalConnectCandidate"):
    assert is_local_param(key) and key not in backup and key in not_logged
  for key in ("ConnectSyncStatus", "ConnectPairingStatus"):  # the app shows them, but can't change them
    assert not is_local_param(key) and key in BLOCKED_PARAMS and key not in backup and key in not_logged
  assert not is_local_param("ConnectPairNewServer") and "ConnectPairNewServer" not in BLOCKED_PARAMS | backup
  assert "LocalConnect" not in json.dumps(json.load(open(os.path.join(os.path.dirname(__file__), "../../sunnylink/settings_ui.json"))))


def test_pairing_code():
  cert = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
  first, second = (pairing_code({"cert": cert, "key": f"{i:064x}"}) for i in (1, 2))
  assert first != second and len(first) == 9


def test_stale_locks_are_removed_anywhere(uploader, tmp_path):
  make(tmp_path / "drives", "00000001--a--0/rlog.lock", "00000001--a--1/rlog.lock", age=301.)
  make(tmp_path / "drives", "00000001--a--2/rlog.lock", age=299.)
  uploader.step(False, False, NOW)
  assert [p.parent.name for p in (tmp_path / "drives").rglob("*.lock")] == ["00000001--a--2"]


def test_bookmarks_go_first_and_are_reported_once(uploader, params, tmp_path):
  root = tmp_path / "drives"
  make(root, *(f"00000002--b--{i}/qlog.zst" for i in range(8)))
  os.setxattr(root / "00000002--b--5", "user.preserve", b"1")
  uploader.step(True, False, NOW)
  assert FakeClient.marked == ["00000002--b--5"]
  while status(params) != "All drives sent":
    uploader.step(True, False, NOW)
  assert FakeClient.marked == ["00000002--b--5"]
  assert [f.split("/")[0][-4:] for f in FakeClient.sent] == ["b--3", "b--4", "b--5", "b--6", "a--0", "a--0", "b--0", "b--1", "b--2", "b--7"]


def paired(params, uploader):
  params.put("LocalConnectPairing", {"address": ADDRESS, "cert": "c", "key": "0"}, block=True)
  params.remove("LocalConnectAddress")


def test_first_pairing_without_an_address(uploader, params):
  params.remove("LocalConnectAddress")
  uploader.step(True, False, NOW)
  assert (status(params), pairing_status(params)) == ("Not paired", "Not paired")
  params.put_bool("ConnectPairNewServer", True, block=True)
  uploader.step(True, False, NOW + 1)
  assert pairing_status(params) == "Searching..." and uploader.is_pairing()
  uploader.open_servers.append(NEW)  # pressed on the server a bit later
  uploader.step(True, False, NOW + 12)
  assert pairing_status(params) == "Paired" and params.get("LocalConnectPairing")["address"] == NEW
  assert not params.get_bool("ConnectPairNewServer") and not uploader.is_pairing() and FakeClient.servers == [NEW]


def test_old_server_gets_the_drives_until_the_new_one_is_confirmed(uploader, params, monkeypatch):
  paired(params, uploader)
  monkeypatch.setattr(FakeClient, "confirmed", [ADDRESS])
  uploader.open_servers.append(NEW)
  params.put_bool("ConnectPairNewServer", True, block=True)
  uploader.step(True, False, NOW)
  assert pairing_status(params) == "Code 1234 5678" and FakeClient.servers == [ADDRESS] and params.get("LocalConnectPairing")["address"] == ADDRESS
  monkeypatch.setattr(FakeClient, "confirmed", [ADDRESS, NEW])
  uploader.step(True, False, NOW + 6)
  assert FakeClient.servers == [ADDRESS, NEW] and len(uploader.made) == 1


def test_a_dead_old_server_does_not_hold_up_the_new_one(uploader, params, monkeypatch):
  paired(params, uploader)
  asked = []
  monkeypatch.setattr(uploader, "_talk", lambda pairing, now: asked.append(now) or (_ for _ in ()).throw(TimeoutError()))
  uploader._pairing = params.get("LocalConnectPairing")
  params.put_bool("ConnectPairNewServer", True, block=True)
  for i in range(30):
    uploader.step(True, False, NOW + i)
  assert len(asked) == 1


@pytest.mark.parametrize("servers,text", [([], "No server found"), ([NEW, "10.0.0.21"], "Several servers")])
def test_search_ends_and_keeps_the_pairing(uploader, params, servers, text):
  paired(params, uploader)
  uploader.open_servers.extend(servers)
  params.put_bool("ConnectPairNewServer", True, block=True)
  end = 0 if servers else 600
  for s in (0, end - 1, end, end + 1):
    uploader.step(True, False, NOW + max(s, 0))
  assert pairing_status(params) == text and not params.get_bool("ConnectPairNewServer") and not uploader.made
  uploader.step(True, False, NOW + 800)
  assert pairing_status(params) == "Paired" and params.get("LocalConnectPairing")["address"] == ADDRESS


def test_unconfirmed_server_is_forgotten(uploader, params, monkeypatch):
  paired(params, uploader)
  monkeypatch.setattr(FakeClient, "confirmed", [ADDRESS])
  params.put("LocalConnectCandidate", {"address": NEW}, block=True)
  uploader.step(True, False, NOW)
  uploader.step(True, False, NOW + 901)
  assert params.get("LocalConnectCandidate") is None and params.get("LocalConnectPairing")["address"] == ADDRESS
  uploader.step(True, False, NOW + 902)
  assert pairing_status(params) == "Not confirmed"


def test_power_loss_while_changing_the_server(uploader, params, monkeypatch, tmp_path):
  paired(params, uploader)
  params.put("LocalConnectCandidate", {"address": NEW}, block=True)
  put = Params.put

  def dies(self, key, *args, **kwargs):
    put(self, key, *args, **kwargs)
    if key == "LocalConnectPairing":
      raise KeyboardInterrupt
  monkeypatch.setattr(Params, "put", dies)
  with pytest.raises(KeyboardInterrupt):
    uploader.step(True, False, NOW)
  monkeypatch.setattr(Params, "put", put)
  after = LocalUploader(params, uploader._root, FakeClient, lambda a: pytest.fail("pairs again"), uploader._routes_file, lambda r: [])
  after.step(True, False, NOW + 60)
  assert params.get("LocalConnectPairing")["address"] == NEW and params.get("LocalConnectCandidate") is None and FakeClient.servers == [NEW]


def test_server_forgot_the_device(uploader, params, monkeypatch):
  paired(params, uploader)
  monkeypatch.setattr(FakeClient, "confirmed", False)
  uploader.step(True, False, NOW)
  uploader.step(True, False, NOW + 5)
  assert pairing_status(params) == "Code 1234 5678" and status(params) == "Not confirmed" and not FakeClient.sent


def test_nothing_stale_is_shown_while_driving(uploader, params):
  uploader.step(True, False, NOW)
  params.put_bool("ConnectPairNewServer", True, block=True)
  uploader.close()
  assert status(params) == "Waits for car off" and not params.get_bool("ConnectPairNewServer")


def test_search_stays_in_the_own_network():
  assert len(hosts_at_home(HOME)) == 254 and hosts_at_home(HOME)[0] == "10.0.0.1"
  assert hosts_at_home(HOME.replace("wlan0", "wwan0")) == [] and hosts_at_home(HEADER) == []
  assert hosts_at_home(HOME.replace("00FFFFFF", "0000FFFF")) == []  # too large
  assert hosts_at_home(HOME.replace("0000000A", "00000008")) == []  # not a home network
  assert ADDRESS not in hosts_at_home(HOME + "tun0 0A00000A 00000000 0005 0 0 0 FFFFFFFF 0 0 0\n")
  assert find_servers(HOME, lambda host: host in (NEW, "10.0.0.3")) == ["10.0.0.3", NEW]


def small_log(root, folder, data=b"small", age=1000):
  (root / folder).mkdir(parents=True)
  for name, content in ((local_uploader.SMALL_LOG, data), ("fcamera.hevc", b"large")):
    (root / folder / name).write_bytes(content)
    os.utime(root / folder / name, (NOW - age, NOW - age))


def test_small_log_outlives_the_minute(tmp_path):
  root = tmp_path / "realdata"
  small_log(root, "00000001--ab--0")
  small_log(root, "00000001--ab--1")
  small_log(root, "00000001--ab--2", age=10)  # may still be written to
  keep = tmp_path / "local_connect_logs"
  local_uploader.keep_logs(str(root), NOW)
  assert sorted(os.listdir(keep)) == ["00000001--ab--0", "00000001--ab--1"]
  assert os.path.samefile(keep / "00000001--ab--0", root / "00000001--ab--0" / "qlog.zst")  # no copy
  assert not list(local_uploader.unsent_logs(str(root)))  # goes out with its minute
  shutil.rmtree(root / "00000001--ab--0")
  first = next(local_uploader.unsent(str(root), NOW))
  assert first == ("00000001--ab--0", "qlog.zst", str(keep / "00000001--ab--0"))
  for path in (first[2], str(root / "00000001--ab--1" / "qlog.zst")):
    os.setxattr(path, local_uploader.SENT_ATTR, b"5")
  assert not list(local_uploader.unsent_logs(str(root)))
  local_uploader.keep_logs(str(root), NOW)
  assert os.listdir(keep) == [] and (root / "00000001--ab--1" / "qlog.zst").exists()


def test_small_logs_have_a_limit(tmp_path, monkeypatch):
  root = tmp_path / "realdata"
  for i in range(4):
    small_log(root, f"00000001--ab--{i}", b"x" * 100, age=1000 - i)
  monkeypatch.setattr(local_uploader, "MAX_KEPT_LOGS", 200)
  local_uploader.keep_logs(str(root), NOW)
  assert len(os.listdir(tmp_path / "local_connect_logs")) == 4  # takes no space yet
  for i in range(3):
    shutil.rmtree(root / f"00000001--ab--{i}")
  local_uploader.keep_logs(str(root), NOW)
  assert sorted(os.listdir(tmp_path / "local_connect_logs")) == ["00000001--ab--1", "00000001--ab--2", "00000001--ab--3"]  # the oldest went


def test_uploader_sends_the_small_log_of_a_deleted_minute(uploader, params):
  paired(params, uploader)
  root = Path(uploader._root)
  small_log(root, "00000009--ab--0")
  uploader.step(False, False, NOW)
  shutil.rmtree(root / "00000009--ab--0")
  uploader.step(True, False, NOW + 1)
  assert FakeClient.sent[0] == "00000009--ab--0/qlog.zst"

import multiprocessing
import os
import time
from unittest.mock import MagicMock

import pytest

from openpilot.common.params import Params
from openpilot.system.athena import manage_athenad
from openpilot.system.manager.process_config import managed_processes


def fake_athenad(pids, name):
  if os.fork() == 0:  # a session, it has to die too
    from openpilot.system.athena.athenad import die_with_parent
    die_with_parent()
    pids.put(os.getpid())
    time.sleep(60)
    os._exit(0)
  pids.put(os.getpid())
  time.sleep(60)


def dead(pid):
  try:
    with open(f"/proc/{pid}/stat") as f:
      return f.read().rsplit(")", 1)[1].split()[0] == "Z"
  except OSError:
    return True


def wait_for(condition):
  end = time.monotonic() + 10
  while not condition() and time.monotonic() < end:
    time.sleep(0.05)
  return condition()


@pytest.fixture
def pids(monkeypatch):
  monkeypatch.setattr(manage_athenad, "CHECK_ENABLED_S", 0.1)
  monkeypatch.setattr(manage_athenad, "launcher", fake_athenad)
  monkeypatch.setattr(manage_athenad, "get_build_metadata", MagicMock())
  monkeypatch.setattr(manage_athenad, "cloudlog", MagicMock())
  return multiprocessing.get_context("fork").Queue()


@pytest.mark.parametrize("param,stops", [("CommaConnectEnabled", True), (None, False)])
def test_daemon_follows_the_setting(pids, param, stops):
  params = Params()
  params.put_bool("CommaConnectEnabled", True, block=True)
  daemon = multiprocessing.get_context("fork").Process(target=manage_athenad.manage_athenad, args=("DongleId", "AthenadPid", pids, pids, param))
  daemon.start()
  try:
    first = [pids.get(timeout=10), pids.get(timeout=10)]
    params.put_bool("CommaConnectEnabled", False, block=True)
    if stops:
      assert wait_for(lambda: all(dead(p) for p in first))
      time.sleep(0.5)
      assert pids.empty()
      params.put_bool("CommaConnectEnabled", True, block=True)
      assert pids.get(timeout=10) not in first
    else:
      time.sleep(0.5)
      assert not any(dead(p) for p in first)
  finally:
    daemon.terminate()
    daemon.join()


def test_uploader():
  params = Params()
  params.put_bool("OnroadUploads", True, block=True)
  uploader = managed_processes["uploader"]
  assert params.get_default_value("CommaConnectEnabled") is True
  for on in (True, False):
    params.put_bool("CommaConnectEnabled", on, block=True)
    assert [uploader.should_run(started, params, None) for started in (True, False)] == [on, on]

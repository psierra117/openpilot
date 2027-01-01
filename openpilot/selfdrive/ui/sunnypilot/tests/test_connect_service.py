import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigInputDialog
from openpilot.selfdrive.ui.sunnypilot.mici.layouts import all_settings, connect_service
from openpilot.selfdrive.ui.sunnypilot.tests.test_all_settings import pushed, tile  # noqa: F401
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.local_connect import Service
from openpilot.system.ui.widgets.nav_widget import NavWidget

KEYS = ("ConnectService", "CommaConnectEnabled", "LocalConnectAddress", "LocalConnectPairing", "LocalConnectStatus")


@pytest.fixture
def params(pushed, monkeypatch):  # noqa: F811
  monkeypatch.setattr(NavWidget, "dismiss", lambda self, callback=None: callback and callback())  # without the animation
  params = Params()
  for key in KEYS:
    params.remove(key)
  return params


def tap(button):
  assert button._click_callback is not None
  button._click_callback()


def choose(params, service):
  """The ways to choose it: the device page and all settings"""
  def device_page():
    button = connect_service.ConnectServiceButton()
    tap(button)
    return lambda stack: stack[-1]._tiles[service]._toggle_callback(True)

  def settings_page():
    settings = all_settings.make_settings()
    settings.refresh()
    page = all_settings.OptionPage(tile(settings, "ConnectService"))
    option = next(t for t in page._scroller.items if isinstance(t, all_settings.OptionTile) and t._option["value"] == service)
    return lambda _: option._on_select(True)
  return device_page, settings_page


@pytest.mark.parametrize("way", [0, 1])
def test_comma_connect_only_after_the_confirmation(params, pushed, monkeypatch, way):  # noqa: F811
  written = []
  put = Params.put
  monkeypatch.setattr(Params, "put", lambda self, key, value, **kwargs: (written.append((key, value)), put(self, key, value, **kwargs)))
  params.put("ConnectService", int(Service.off), block=True)
  choose(params, Service.local)[way]()(pushed)
  assert params.get("ConnectService") == Service.local and not any(isinstance(w, BigConfirmationDialog) for w in pushed)
  assert ("ConnectService", 0) not in written

  choose(params, Service.comma)[way]()(pushed)
  assert isinstance(pushed[-1], BigConfirmationDialog) and params.get("ConnectService") == Service.local
  pushed[-1]._on_confirm()
  assert params.get("ConnectService") == Service.comma


def test_entering_the_address_pairs_again(params, pushed, monkeypatch):  # noqa: F811
  params.put("ConnectService", int(Service.local), block=True)
  button = connect_service.LocalConnectButton()
  assert button._local and button.value == "Enter address"
  params.put("LocalConnectPairing", {"address": "10.0.0.10"}, block=True)
  tap(button)
  assert isinstance(pushed[-1], BigInputDialog)
  button._save(" 10.0.0.10 ")
  assert params.get("LocalConnectAddress") == "10.0.0.10" and params.get("LocalConnectPairing") is None
  assert button.value == "Starting..."
  params.put("LocalConnectStatus", "12 files left", block=True)
  button.refresh()
  assert button.value == "12 files left"
  monkeypatch.setattr(ui_state, "started", True)
  button.refresh()
  assert button.value == "Waits for car off"
  params.put("ConnectService", int(Service.off), block=True)
  button.refresh()
  assert not button._local

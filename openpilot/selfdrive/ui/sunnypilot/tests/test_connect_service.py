import pytest

from openpilot.common.params import Params
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigInputDialog
from openpilot.selfdrive.ui.sunnypilot.mici.layouts import additional_settings, connect_service
from openpilot.selfdrive.ui.sunnypilot.tests.test_additional_settings import pushed, tile  # noqa: F401
from openpilot.sunnypilot.local_connect import Service
from openpilot.system.ui.widgets.nav_widget import NavWidget

KEYS = ("ConnectService", "CommaConnectEnabled", "LocalConnectPairing", "LocalConnectCandidate", "ConnectSyncStatus", "ConnectPairingStatus",
        "ConnectPairNewServer")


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


def choose(service):
  settings = additional_settings.make_settings()
  settings.refresh()
  page = additional_settings.OptionPage(tile(settings, "ConnectService"))
  option = next(t for t in page._scroller.items if isinstance(t, additional_settings.OptionTile) and t._option["value"] == service)
  option._on_select(True)


def test_comma_connect_only_after_the_confirmation(params, pushed, monkeypatch):  # noqa: F811
  written = []
  put = Params.put
  monkeypatch.setattr(Params, "put", lambda self, key, value, **kwargs: (written.append((key, value)), put(self, key, value, **kwargs)))
  params.put("ConnectService", int(Service.off), block=True)
  choose(Service.local)
  assert params.get("ConnectService") == Service.local and not any(isinstance(w, BigConfirmationDialog) for w in pushed)
  assert ("ConnectService", 0) not in written

  choose(Service.comma)
  assert isinstance(pushed[-1], BigConfirmationDialog) and params.get("ConnectService") == Service.local
  pushed[-1]._on_confirm()
  assert params.get("ConnectService") == Service.comma


def test_pairing_from_the_tile(params, pushed, monkeypatch):  # noqa: F811
  params.put("LocalConnectPairing", {"address": "10.0.0.10"}, block=True)
  settings = additional_settings.make_settings()
  settings.refresh()
  button = tile(settings, "ConnectPairNewServer")
  assert isinstance(button, additional_settings.PairTile)
  tap(button)
  search, enter = pushed[-1]._scroller.items
  tap(enter)
  assert isinstance(pushed[-1], BigInputDialog)
  monkeypatch.setattr(pushed[-1]._keyboard, "text", lambda: " 10.0.0.20 ")
  pushed[-1]._confirm_callback()
  assert params.get("LocalConnectCandidate") == {"address": "10.0.0.20"}
  assert params.get("LocalConnectPairing") == {"address": "10.0.0.10"}  # stays until the new one is confirmed
  tap(search)
  assert params.get_bool("ConnectPairNewServer")


def test_app_rows_only_with_local_connect(params):
  sections = [s for p in additional_settings.load_settings()["panels"] for s in p["sections"]]
  items = {i["key"]: i for s in sections for i in additional_settings.flatten_section(s)}
  for service in Service:
    params.put("ConnectService", int(service), block=True)
    settings = additional_settings.make_settings()
    settings.refresh()
    for key in ("ConnectSyncStatus", "ConnectPairingStatus", "ConnectPairNewServer"):
      assert settings.visible(items[key]) == (service == Service.local)


def test_reminder_opens_the_chosen_service(params, pushed, monkeypatch):  # noqa: F811
  monkeypatch.setattr(connect_service.QR, "_generate_qr_code", lambda self: None)
  comma = []
  for service in Service:
    params.put("ConnectService", int(service), block=True)
    connect_service.finish_setup(lambda: comma.append(1))
  assert len(comma) == 2 and [type(w) for w in pushed] == [connect_service.FinishSetupPage]
  page = pushed[0]
  assert page._qr._url == connect_service.SERVER_URL
  tap(page._scroller.items[-1])
  assert isinstance(pushed[-1], connect_service.PairPage)

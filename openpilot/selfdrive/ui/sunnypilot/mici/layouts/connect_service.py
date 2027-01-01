"""Which service gets the drives, and pairing with the local connect server, on the network page"""
from collections.abc import Callable

import raylib_nb as rl

from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigInputDialog
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.local_connect import (CANDIDATE_PARAM, PAIR_PARAM, PAIRED, PAIRING_PARAM, PAIRING_STATUS_PARAM, PARAM, SYNC_STATUS_PARAM, Service,
                                                get_service)
from openpilot.sunnypilot.local_connect.client import parse_address
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

SERVER_URL = "https://github.com/psierra117/local-connect"
LABELS = {Service.comma: "comma connect", Service.local: "local connect", Service.off: "off"}


def confirm_comma_connect(choose: Callable[[], None]) -> None:
  gui_app.push_widget(BigConfirmationDialog("slide to upload\nto comma", gui_app.texture("icons_mici/settings/device/lkas.png", 110, 110), choose))


class ServicePage(NavScroller):
  """A page and not a tile that steps through them: nothing is uploaded to comma on the way from off to local connect"""
  def __init__(self, chosen: Callable[[], None]):
    super().__init__()
    self._chosen = chosen
    self._tiles = {service: BigToggle(label, toggle_callback=lambda _, s=service: self._select(s)) for service, label in LABELS.items()}
    self._scroller.add_widgets(list(self._tiles.values()))

  def show_event(self):
    super().show_event()
    self._show_selected()

  def _show_selected(self):
    for service, tile in self._tiles.items():
      tile.set_checked(service == get_service(ui_state.params))

  def _select(self, service: Service):
    self._show_selected()  # stays as it is until it's written
    if service == Service.comma and get_service(ui_state.params) != Service.comma:
      confirm_comma_connect(lambda: self._write(service))
    else:
      self._write(service)

  def _write(self, service: Service):
    ui_state.params.put(PARAM, int(service), block=True)
    self.dismiss(self._chosen)


class ConnectServiceButton(BigButton):
  def __init__(self):
    super().__init__("connect service", " ", description="comma connect uploads drives to comma. local connect sends them to your own server in " +
                                                         "your home network. With off they stay on the device.\n" +
                                                         "Drives recorded with local connect or off are not uploaded to comma later.")
    self.set_click_callback(lambda: gui_app.push_widget(ServicePage(self.refresh)))
    self.refresh()

  def _update_label_layout(self):
    super()._update_label_layout()
    self._label.set_font_size(42)  # two lines and the value

  def refresh(self):
    self.set_value(LABELS[get_service(ui_state.params)])


class PairPage(NavScroller):
  """Another server, or the first one. The old one stays until the new one is confirmed"""
  def __init__(self, chosen: Callable[[], None]):
    super().__init__()
    search = BigButton("find my server", "", description="First press Pair a comma on your server's page. It looks for the server in your home Wi-Fi " +
                                                        "for 10 minutes and shows a code then. Confirm it on the server if it's the same there.")
    search.set_click_callback(lambda: self._start(PAIR_PARAM, True, chosen))
    enter = BigButton("enter address", "", description="For a server with another port, or if it isn't found.")
    enter.set_click_callback(lambda: gui_app.push_widget(BigInputDialog(
      "server address...", self._address(), text_validator=lambda text: parse_address(text) is not None,
      confirm_callback=lambda text: self._start(CANDIDATE_PARAM, {"address": text.strip()}, chosen))))
    self._scroller.add_widgets([search, enter])

  @staticmethod
  def _address() -> str:
    server = ui_state.params.get(CANDIDATE_PARAM) or ui_state.params.get(PAIRING_PARAM) or {}
    return server.get("address", "")

  def _start(self, param: str, value, chosen: Callable[[], None]):
    ui_state.params.put(param, value, block=True)
    self.dismiss(chosen)


class FinishSetupPage(NavScroller):
  """How to get a server, and pairing with it. Opened by the reminder that none is paired"""
  def __init__(self):
    super().__init__()
    self._qr = QR(SERVER_URL)
    pair = BigButton("pair with server", "")
    pair.set_click_callback(lambda: gui_app.push_widget(PairPage(lambda: None)))
    self._scroller.add_widgets([
      self._qr,
      GreyBigButton("finish setup", "scan to set up your local connect server", gui_app.texture("icons_mici/settings/device/green_settings.png", 64, 64)),
      pair,
    ])

  def _update_layout_rects(self):
    super()._update_layout_rects()
    self._qr.set_rect(rl.Rectangle(self._qr.rect.x, self._qr.rect.y, self._rect.height, self._rect.height))


def finish_setup(show_comma_pairing: Callable[[], None]) -> None:
  if get_service(ui_state.params) == Service.local:
    gui_app.push_widget(FinishSetupPage())
  else:
    show_comma_pairing()


class LocalConnectButton(BigButton):
  """What it is doing, and a tap to pair with a server"""
  def __init__(self):
    super().__init__("local connect", " ", description="Sends drives to your own server while the car is off and the device is in your home " +
                                                       "Wi-Fi.\nTap to pair with a server. How to set one up: github.com/psierra117/local-connect")
    self._local = False
    self.set_visible(lambda: self._local)
    self.set_enabled(ui_state.is_offroad)
    self.set_click_callback(lambda: gui_app.push_widget(PairPage(self.refresh)))
    self.refresh()

  def refresh(self):
    self._local = get_service(ui_state.params) == Service.local
    if not self._local:
      return
    pairing = ui_state.params.get(PAIRING_STATUS_PARAM)
    if not ui_state.is_offroad():
      self.set_value("Waits for car off")
    elif pairing and pairing != PAIRED:
      self.set_value("Tap to pair" if pairing == "Not paired" else pairing)
    else:
      self.set_value(ui_state.params.get(SYNC_STATUS_PARAM) or "Starting...")

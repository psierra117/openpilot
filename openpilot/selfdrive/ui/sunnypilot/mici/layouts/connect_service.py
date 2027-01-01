"""Which service gets the drives, and the address of the local connect server, on the device page"""
from collections.abc import Callable

from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigInputDialog
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.local_connect import ADDRESS_PARAM, PAIRING_PARAM, PARAM, STATUS_PARAM, Service, get_service
from openpilot.sunnypilot.local_connect.client import parse_address
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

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


class LocalConnectButton(BigButton):
  """What it is doing, and a tap to enter the server's address"""
  def __init__(self):
    super().__init__("local connect", " ", description="Sends drives to your own server while the car is off and the device is in your home " +
                                                       "Wi-Fi.\nTap to enter the server's address. It shows a code then, confirm the same one on the " +
                                                       "server. Enter the address again if it says wrong server.")
    self._local = False
    self.set_visible(lambda: self._local)
    self.set_click_callback(self._enter_address)
    self.refresh()

  def refresh(self):
    self._local = get_service(ui_state.params) == Service.local
    if not self._local:
      return
    if not ui_state.params.get(ADDRESS_PARAM):
      self.set_value("Enter address")
    elif not ui_state.is_offroad():
      self.set_value("Waits for car off")
    else:
      self.set_value(ui_state.params.get(STATUS_PARAM) or "Starting...")

  def _enter_address(self):
    gui_app.push_widget(BigInputDialog("server address...", ui_state.params.get(ADDRESS_PARAM) or "", confirm_callback=self._save,
                                       text_validator=lambda text: parse_address(text) is not None))

  def _save(self, text: str):
    ui_state.params.put(ADDRESS_PARAM, text.strip(), block=True)
    ui_state.params.remove(PAIRING_PARAM)  # pairs again, also with the same address
    self.refresh()

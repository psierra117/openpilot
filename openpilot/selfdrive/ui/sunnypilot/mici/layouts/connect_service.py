"""Pairing with the local connect server, and the confirmation before drives go to comma"""
from collections.abc import Callable

import raylib_nb as rl

from openpilot.selfdrive.ui.mici.widgets.button import BigButton, GreyBigButton
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog, BigInputDialog
from openpilot.selfdrive.ui.mici.widgets.qr import QR
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.local_connect import CANDIDATE_PARAM, PAIR_PARAM, PAIRING_PARAM, Service, get_service
from openpilot.sunnypilot.local_connect.client import parse_address
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

SERVER_URL = "https://github.com/psierra117/local-connect"


def confirm_comma_connect(choose: Callable[[], None]) -> None:
  gui_app.push_widget(BigConfirmationDialog("slide to upload\nto comma", gui_app.texture("icons_mici/settings/device/lkas.png", 110, 110), choose))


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

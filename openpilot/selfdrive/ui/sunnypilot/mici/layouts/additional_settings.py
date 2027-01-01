"""
The settings of the sunnylink app that the comma four has nowhere else, built from the same settings_ui.json. Only while offroad.
"""
import raylib_nb as rl

from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.ui.mici.layouts.settings.initial_cruise_speed import InitialCruiseSpeedPicker
from openpilot.selfdrive.ui.mici.widgets.button import BigButton, BigToggle
from openpilot.selfdrive.ui.mici.widgets.dialog import BigConfirmationDialog
from openpilot.selfdrive.ui.sunnypilot.mici.layouts.connect_service import PairPage, confirm_comma_connect
from openpilot.selfdrive.ui.ui_state import ui_state
from openpilot.sunnypilot.local_connect import PAIR_PARAM, PARAM as CONNECT_PARAM, Service
from openpilot.sunnypilot.sunnylink.local_settings import CONFIRM_KEYS, LocalSettings, flatten_items, flatten_section, load_settings
from openpilot.system.ui.lib.application import gui_app
from openpilot.system.ui.widgets.scroller import NavScroller

FLAT_ITEMS = 6  # a page with more settings than this shows its sections first
REFRESH_INTERVAL = 2.0  # s, for changes from the app
FONT_SIZES = (48, 42, 38, 34, 30, 26)
TITLE_HEIGHT = 90  # next to a value or the toggle's pill
# These are in the device's other menus
ELSEWHERE = {
  "LongitudinalPersonality", "IsLdwEnabled", "AlwaysOnDM", "OpenpilotEnabledToggle",  # driving
  "IsMetric", "RecordFront", "RecordAudio", "OffroadMode",  # device
  "AdbEnabled", "SshEnabled", "JoystickDebugMode", "LongitudinalManeuverMode", "LateralManeuverMode", "AlphaLongitudinalEnabled",  # developer
  "NavigationEnabled", "ShowDebugInfo",  # developer
  "Blendful",  # models
}
ICONS = {
  "steering": ("../../sunnypilot/selfdrive/assets/offroad/icon_lateral.png", 70, 70),
  "cruise": ("icons_mici/longitudinal/speed_dial.png", 75, 64),
  "display": ("../../sunnypilot/selfdrive/assets/offroad/icon_display.png", 70, 70),
  "visuals": ("../../sunnypilot/selfdrive/assets/offroad/icon_visuals.png", 70, 70),
  "toggles": ("../../sunnypilot/selfdrive/assets/offroad/icon_toggle.png", 70, 70),
  "device": ("icons_mici/settings/device_icon.png", 72, 58),
  "software": ("icons_mici/settings/software.png", 64, 75),
  "developer": ("icons_mici/settings/developer_icon.png", 64, 60),
  "models": ("../../sunnypilot/selfdrive/assets/offroad/icon_models.png", 70, 70),
  "vehicle": ("../../sunnypilot/selfdrive/assets/offroad/icon_vehicle.png", 70, 70),
}


def make_settings() -> LocalSettings:
  return LocalSettings(ui_state.params, ui_state.is_offroad, lambda: ui_state.engaged)


def section_items(section: dict) -> list[dict]:
  return [item for item in flatten_section(section) if item["key"] not in ELSEWHERE]


def fit_title(button: BigButton, height: int) -> None:
  """The largest font size with which the title fits, some are long"""
  width = int(button.rect.width - button.LABEL_HORIZONTAL_PADDING * 2)
  for size in FONT_SIZES:
    button._label.set_font_size(size)
    if button._label.get_content_height(width) <= height:
      break


def item_help(item: dict) -> str:
  return "\n".join(t for t in (item.get("description"), item.get("details")) if t)


class SettingTile(BigButton):
  """What all tiles of a setting share. The rules are only evaluated again when the settings changed"""
  def _init_setting(self, settings: LocalSettings, item: dict):
    self._settings = settings
    self._item = item
    self._version = -1
    self._shown = self._usable = False
    self.set_visible(lambda: self._sync()._shown)
    self.set_enabled(lambda: self._sync()._usable and settings.is_offroad())
    self._sync()

  def _sync(self):
    if self._version != self._settings.version:
      self._version = self._settings.version
      self._shown = self._settings.visible(self._item)
      self._usable = self._settings.enabled(self._item)
      title = self._settings.title(self._item)
      if title != self.text:
        self.set_text(title)
      self._show_value()
    return self

  def _update_label_layout(self):
    super()._update_label_layout()
    fit_title(self, TITLE_HEIGHT)

  def _show_value(self):
    raise NotImplementedError

  def _write(self, value, option: dict | None = None):
    if self._settings.write(self._item, value, option):
      ui_state.update_params()  # also turns off what doesn't go together
    self._settings.refresh()

  def _confirm(self, text: str, write):
    if self._item["key"] in CONFIRM_KEYS:
      icon = gui_app.texture("icons_mici/settings/device/lkas.png", 110, 110)
      gui_app.push_widget(BigConfirmationDialog(text, icon, write, red=True))
    else:
      write()


class ToggleTile(SettingTile, BigToggle):
  def __init__(self, settings: LocalSettings, item: dict):
    BigToggle.__init__(self, item["title"], toggle_callback=self._on_toggle, description=item_help(item))
    self._init_setting(settings, item)

  def _show_value(self):
    self.set_checked(bool(self._settings.value(self._item["key"])))

  def _on_toggle(self, checked: bool):
    self._show_value()  # stays as it is until it's written
    self._confirm("slide to turn on" if checked else "slide to turn off", lambda: self._write(checked))


class ValueTile(SettingTile, BigButton):
  """A setting with options or a number, a tap opens the list or the dial"""
  def __init__(self, settings: LocalSettings, item: dict):
    BigButton.__init__(self, item["title"], " ", description=item_help(item))
    self._init_setting(settings, item)
    self.set_click_callback(lambda: gui_app.push_widget(OptionPage(self) if "options" in item else NumberDial(self)))

  def _show_value(self):
    self.set_value(self._settings.label(self._item))


class InfoTile(SettingTile, BigButton):
  """Only shows a value"""
  def __init__(self, settings: LocalSettings, item: dict):
    BigButton.__init__(self, item["title"], " ", description=item_help(item))
    self._init_setting(settings, item)

  def _show_value(self):
    self.set_value(self._settings.label(self._item) or " ")


class PairTile(SettingTile, BigButton):
  """A switch in the app. Here the address can be entered as well"""
  def __init__(self, settings: LocalSettings, item: dict):
    BigButton.__init__(self, item["title"], "", description="Tap to find your server or to enter its address. The old server stays until you have " +
                                                            "confirmed the new one.")
    self._init_setting(settings, item)
    self.set_click_callback(lambda: gui_app.push_widget(PairPage(settings.refresh)))

  def _show_value(self):
    pass


class OptionTile(BigToggle):
  def __init__(self, tile: ValueTile, option: dict, page: "OptionPage"):
    super().__init__(option["label"], toggle_callback=self._on_select)
    self._tile, self._option, self._page = tile, option, page
    settings, item = tile._settings, tile._item
    self._usable = settings.option_enabled(item, option)
    self.set_enabled(lambda: self._usable and settings.is_offroad())
    self._show_selected()

  def _update_label_layout(self):
    super()._update_label_layout()
    fit_title(self, TITLE_HEIGHT)

  def _show_selected(self):
    idx = self._tile._settings.option_index(self._tile._item)
    self.set_checked(idx is not None and self._tile._item["options"][idx] is self._option)

  def _on_select(self, _):
    self._show_selected()
    if (self._tile._item["key"], self._option["value"]) == (CONNECT_PARAM, Service.comma):
      confirm_comma_connect(self._write)
    else:
      self._write()

  def _write(self):
    self._page.dismiss(lambda: self._tile._write(self._option["value"], self._option))


class OptionPage(NavScroller):
  def __init__(self, tile: ValueTile):
    super().__init__()
    self._scroller.add_widgets([OptionTile(tile, option, self) for option in tile._item["options"]])


class NumberDial(InitialCruiseSpeedPicker):
  def __init__(self, tile: ValueTile):
    settings, item = tile._settings, tile._item
    numbers = settings.numbers(item)
    labels = [settings.number_label(item, n) for n in numbers]
    self._unit = settings.unit(item)
    super().__init__(lambda: None, lambda: (labels, settings.number_index(item)), lambda label: tile._write(numbers[labels.index(label)]))

  def show_event(self):
    super().show_event()
    self._unit_label.set_text(self._unit)


class SettingsPage(NavScroller):
  """Tiles which follow the settings, also when they are changed in the app meanwhile"""
  def __init__(self, settings: LocalSettings):
    super().__init__()
    self._settings = settings
    self._refreshed = 0.0

  def show_event(self):
    super().show_event()
    self._settings.refresh()
    self._refreshed = rl.get_time()

  def _update_state(self):
    super()._update_state()
    if self.enabled and rl.get_time() - self._refreshed > REFRESH_INTERVAL:
      self._settings.refresh(capabilities=False)
      self._refreshed = rl.get_time()


def make_tile(settings: LocalSettings, item: dict) -> BigButton:
  if item["key"] == PAIR_PARAM:
    return PairTile(settings, item)
  return {"toggle": ToggleTile, "info": InfoTile}.get(item["widget"], ValueTile)(settings, item)


class ItemsPage(SettingsPage):
  def __init__(self, settings: LocalSettings, items: list[dict]):
    super().__init__(settings)
    self._scroller.add_widgets([make_tile(settings, item) for item in items])


class PageButton(BigButton):
  """Opens a page, which is built the first time. Hidden while nothing on it can be shown"""
  def __init__(self, title: str, settings: LocalSettings, items: list[dict], make_page, icon=None, description: str = ""):
    super().__init__(title, "", icon, description=description)
    self._settings, self._items, self._make_page = settings, items, make_page
    self._page: NavScroller | None = None
    self._version = -1
    self._shown = False
    self.set_visible(self._any_visible)
    self.set_click_callback(self._open)

  def _update_label_layout(self):
    super()._update_label_layout()
    fit_title(self, TITLE_HEIGHT if self._txt_icon else TITLE_HEIGHT + 40)

  def _any_visible(self) -> bool:
    if self._version != self._settings.version:
      self._version = self._settings.version
      self._shown = any(self._settings.visible(item) for item in self._items)
    return self._shown

  def _open(self):
    if self._page is None:
      self._page = self._make_page()
    gui_app.push_widget(self._page)


class PanelPage(SettingsPage):
  """A category. Settings without a section title are on the page, the other sections have their own"""
  def __init__(self, settings: LocalSettings, sections: list[dict]):
    super().__init__(settings)
    groups = [(section, section_items(section)) for section in sections]
    flat = sum(len(items) for _, items in groups) <= FLAT_ITEMS
    for section, items in groups:
      if flat or not section.get("title"):
        self._scroller.add_widgets([make_tile(settings, item) for item in items])
      elif items:
        self._scroller.add_widget(PageButton(section["title"], settings, items, lambda items=items: ItemsPage(settings, items),
                                             description=section.get("description") or ""))


class AdditionalSettingsLayoutMici(SettingsPage):
  def __init__(self):
    super().__init__(make_settings())
    settings = self._settings
    data = load_settings()
    settings.refresh()

    def icon(name: str):
      return gui_app.texture(*ICONS[name]) if name in ICONS else None

    for panel in sorted(data["panels"], key=lambda p: p.get("order", 0)):
      sections = panel.get("sections") or [{"items": panel.get("items") or []}]
      items = [item for section in sections for item in section_items(section)]
      self._scroller.add_widget(PageButton(panel["label"], settings, items, lambda sections=sections: PanelPage(settings, sections),
                                           icon(panel["id"]), panel.get("description") or ""))
    for brand, vehicle in data["vehicle_settings"].items():
      of_brand = [{"type": "capability", "field": "brand", "equals": brand}]
      items = flatten_items(vehicle["items"], of_brand, [])
      self._scroller.add_widget(PageButton(vehicle["title"], settings, items, lambda items=items: ItemsPage(settings, items), icon("vehicle")))


def open_additional_settings(cache: dict) -> None:
  """A problem in here must not take the UI down"""
  if not ui_state.is_offroad():
    return
  try:
    if "page" not in cache:
      cache["page"] = AdditionalSettingsLayoutMici()
    gui_app.push_widget(cache["page"])
  except Exception:
    cloudlog.exception("additional settings: failed to open")

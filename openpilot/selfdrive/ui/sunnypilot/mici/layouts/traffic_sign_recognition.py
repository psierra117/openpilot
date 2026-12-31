"""Traffic Sign Recognition on the driving page, the same param as in sunnylink"""
from openpilot.selfdrive.ui.mici.widgets.button import BigMultiParamToggle
from openpilot.sunnypilot.tsr import PARAM

OPTIONS = ["off", "show only", "assist"]


class TrafficSignRecognitionToggle(BigMultiParamToggle):
  def __init__(self):
    super().__init__("traffic sign recognition (experimental)", PARAM, OPTIONS,
                     description="Reads speed limit signs with the camera.\n" +
                                 "Show only displays them. Assist also offers them to Speed Limit Assist, you confirm each one.\n" +
                                 "Needs your own network files, see the README.")

  def _get_label_font_size(self):
    return 28  # the option is below

  def refresh(self):
    self._load_value()

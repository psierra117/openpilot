from types import SimpleNamespace

from openpilot.system.ui.sunnypilot.widgets import screen_saver


def saver(mocker, tmp_path, texture, exists=True):
  path = tmp_path / "logo.png"
  if exists:
    path.write_bytes(b"x")
  mocker.patch.object(screen_saver, "LOGO_PATH", str(path))
  mocker.patch.object(screen_saver.gui_app, "texture", side_effect=texture)
  mocker.patch.object(screen_saver.rl, "get_frame_time", return_value=0.05)
  mocker.patch.object(screen_saver.gui_app, "font", return_value=None)
  mocker.patch.object(screen_saver, "measure_text_cached", return_value=SimpleNamespace(x=100, y=20))
  s = screen_saver.ScreenSaverSP()
  s.initialize()
  return s


def test_logo_stays_on_the_screen(mocker, tmp_path):
  s = saver(mocker, tmp_path, lambda *args: SimpleNamespace(width=230, height=80))
  for _ in range(2000):
    s._update_state()
    assert 0 <= s.x <= s.rect.width - 230 and 0 <= s.y <= s.rect.height - 80


def test_text_without_a_usable_logo(mocker, tmp_path):
  assert saver(mocker, tmp_path, ZeroDivisionError)._logo is None
  s = saver(mocker, tmp_path, None, exists=False)
  s._update_state()
  assert s._logo is None and s.logo_width == 100

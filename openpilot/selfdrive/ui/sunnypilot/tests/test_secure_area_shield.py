import itertools

import pytest
import raylib_nb as rl

from openpilot.selfdrive.ui.sunnypilot.mici.onroad import secure_area_shield as module


@pytest.fixture
def drawn(monkeypatch):
  calls = []
  monkeypatch.setattr(module.rl, "draw_triangle_fan", lambda points, n, color: calls.append((points, n, color)))
  return calls


def frames(shield, monkeypatch, area, hidden=False, n=30):
  monkeypatch.setattr(module, "in_area", lambda: area)
  shield._next_check = 0.
  for _ in range(n):
    shield.render(rl.Rectangle(0, 0, 536, 240), hidden)


def test_only_in_an_area(monkeypatch, drawn):
  shield = module.SecureAreaShield()
  frames(shield, monkeypatch, False)
  assert not drawn
  frames(shield, monkeypatch, True)
  assert drawn and not shield._broken
  frames(shield, monkeypatch, True, hidden=True, n=200)
  drawn.clear()
  frames(shield, monkeypatch, True, hidden=True)
  assert not drawn


def test_points_are_counterclockwise():
  """raylib doesn't draw the other side of a triangle"""
  center, *points = module.shield(52, 102, 1.)
  for a, b in itertools.pairwise(points):
    assert (a.x - center.x) * (b.y - center.y) - (a.y - center.y) * (b.x - center.x) < 0
  assert min(p.y for p in points) == 102 and max(p.y for p in points) == 148


def test_an_error_turns_it_off(monkeypatch, drawn):
  shield = module.SecureAreaShield()
  monkeypatch.setattr(module, "in_area", lambda: 1 / 0)
  shield.render(rl.Rectangle(0, 0, 536, 240), False)
  assert shield._broken

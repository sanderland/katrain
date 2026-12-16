from pathlib import Path
from types import SimpleNamespace

from kivy.graphics.context_instructions import Color
from pysgf import Move

from katrain.core.game import KaTrainSGF
from katrain.core.game_node import GameNode
from katrain.gui.theme import Theme
from katrain.gui.widgets import movetree as movetree_module
from katrain.gui.widgets.movetree import MoveTreeCanvas


class _MoveTreeCanvasForTest(MoveTreeCanvas):
    def build_dropdown(self):
        pass


def _canvas_colors(canvas):
    return [tuple(instr.rgba) for instr in canvas.canvas.children if isinstance(instr, Color)]


def test_navigation_reuses_move_tree_layout_and_draws_highlights(monkeypatch):
    root = GameNode(properties={"SZ": 19})
    branches = [GameNode(parent=root, move=Move((x, 0), player="B")) for x in range(3)]
    canvas = _MoveTreeCanvasForTest()
    canvas.scroll_view_widget = SimpleNamespace(
        min_height=50,
        redraw_tree_trigger=lambda *_: None,
        scroll_to_pixel=lambda *_: None,
    )

    layout_calls = 0
    orig_compute_layout = canvas._compute_layout

    def counting_compute_layout(*args, **kwargs):
        nonlocal layout_calls
        layout_calls += 1
        return orig_compute_layout(*args, **kwargs)

    monkeypatch.setattr(canvas, "_compute_layout", counting_compute_layout)

    canvas.draw_move_tree(root, None)
    assert layout_calls == 1
    assert tuple(Theme.MOVE_TREE_CURRENT) in _canvas_colors(canvas)

    canvas.draw_move_tree(branches[0], None)
    canvas.menu_selected_node = branches[1]
    canvas.draw_move_tree(branches[0], None)
    assert layout_calls == 1
    colors = _canvas_colors(canvas)
    assert tuple(Theme.MOVE_TREE_CURRENT) in colors
    assert tuple(Theme.MOVE_TREE_SELECTED) in colors

    canvas.invalidate_layout()
    canvas.draw_move_tree(branches[0], None)
    assert layout_calls == 2
    assert tuple(Theme.MOVE_TREE_CURRENT) in _canvas_colors(canvas)


def test_scrolling_redraws_only_visible_nodes(monkeypatch):
    root = GameNode(properties={"SZ": 19})
    nodes = [root]
    parent = root
    for x in range(20):
        parent = GameNode(parent=parent, move=Move((x, 0), player="B"))
        nodes.append(parent)

    drawn_texts = []
    orig_draw_text = movetree_module.draw_text

    def recording_draw_text(*args, **kwargs):
        drawn_texts.append(kwargs["text"])
        return orig_draw_text(*args, **kwargs)

    monkeypatch.setattr(movetree_module, "draw_text", recording_draw_text)

    canvas = _MoveTreeCanvasForTest()
    scroll_view = SimpleNamespace(
        min_height=50,
        width=60,
        height=60,
        scroll_x=0,
        scroll_y=0,
        redraw_tree_trigger=lambda *_: None,
        scroll_to_pixel=lambda *_: None,
        bind=lambda **_kwargs: None,
    )
    canvas.scroll_view_widget = scroll_view

    canvas.draw_move_tree(nodes[-1], None)
    left_drawn = set(drawn_texts)
    assert "0" in left_drawn
    assert "20" not in left_drawn
    assert len(left_drawn) < len(nodes)

    drawn_texts.clear()
    scroll_view.scroll_x = 1
    canvas._redraw_visible_tree()
    right_drawn = set(drawn_texts)
    assert "20" in right_drawn
    assert "0" not in right_drawn
    assert len(right_drawn) < len(nodes)


def test_large_branched_sgf_reuses_layout_and_culls_viewport(monkeypatch):
    sgf_path = Path(__file__).parent / "data" / "txwq multi branched.sgf"
    root = KaTrainSGF.parse_file(str(sgf_path))
    total_nodes = len(root.nodes_in_tree)
    assert total_nodes > 1000

    drawn_count = 0
    orig_draw_text = movetree_module.draw_text

    def counting_draw_text(*args, **kwargs):
        nonlocal drawn_count
        drawn_count += 1
        return orig_draw_text(*args, **kwargs)

    monkeypatch.setattr(movetree_module, "draw_text", counting_draw_text)

    canvas = _MoveTreeCanvasForTest()
    canvas.scroll_view_widget = SimpleNamespace(
        min_height=80,
        width=300,
        height=120,
        scroll_x=0,
        scroll_y=1,
        redraw_tree_trigger=lambda *_: None,
        scroll_to_pixel=lambda *_: None,
        bind=lambda **_kwargs: None,
    )

    layout_calls = 0
    orig_compute_layout = canvas._compute_layout

    def counting_compute_layout(*args, **kwargs):
        nonlocal layout_calls
        layout_calls += 1
        return orig_compute_layout(*args, **kwargs)

    monkeypatch.setattr(canvas, "_compute_layout", counting_compute_layout)

    canvas.draw_move_tree(root, None)
    assert layout_calls == 1
    assert len(canvas.move_xy_pos) == total_nodes
    assert 0 < drawn_count < 200
    assert tuple(Theme.MOVE_TREE_CURRENT) in _canvas_colors(canvas)

    drawn_count = 0
    next_node = root.children[0]
    canvas.draw_move_tree(next_node, None)
    assert layout_calls == 1
    assert 0 < drawn_count < 200
    assert tuple(Theme.MOVE_TREE_CURRENT) in _canvas_colors(canvas)

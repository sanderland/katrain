from types import SimpleNamespace

from pysgf import Move

from katrain.core.game_node import GameNode
from katrain.gui.theme import Theme
from katrain.gui.widgets.movetree import MoveTreeCanvas


class _MoveTreeCanvasForTest(MoveTreeCanvas):
    def build_dropdown(self):
        pass


def test_navigation_reuses_move_tree_layout():
    root = GameNode(properties={"SZ": 19})
    branches = [GameNode(parent=root, move=Move((x, 0), player="B")) for x in range(3)]
    canvas = _MoveTreeCanvasForTest()
    canvas.scroll_view_widget = SimpleNamespace(
        min_height=50,
        redraw_tree_trigger=lambda *_: None,
        scroll_to_pixel=lambda *_: None,
    )

    canvas.draw_move_tree(root, None)
    current_marker = canvas._current_marker
    selected_marker = canvas._selected_marker

    canvas.draw_move_tree(branches[0], None)
    canvas.menu_selected_node = branches[1]
    canvas.draw_move_tree(branches[0], None)

    assert canvas._current_marker is current_marker
    assert canvas._selected_marker is selected_marker
    assert canvas._current_marker[0].rgba == Theme.MOVE_TREE_CURRENT
    assert canvas._selected_marker[0].rgba == Theme.MOVE_TREE_SELECTED

    canvas.invalidate_layout()
    canvas.draw_move_tree(branches[0], None)
    assert canvas._current_marker is not current_marker


def test_scrolling_redraws_only_visible_nodes():
    root = GameNode(properties={"SZ": 19})
    nodes = [root]
    parent = root
    for x in range(20):
        parent = GameNode(parent=parent, move=Move((x, 0), player="B"))
        nodes.append(parent)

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
    left_nodes = {
        node for node, pos in canvas.move_xy_pos.items()
        if canvas._get_visible_bounds()[0] <= pos[0] <= canvas._get_visible_bounds()[2]
    }

    scroll_view.scroll_x = 1
    canvas._redraw_visible_tree()
    right_nodes = {
        node for node, pos in canvas.move_xy_pos.items()
        if canvas._get_visible_bounds()[0] <= pos[0] <= canvas._get_visible_bounds()[2]
    }

    assert left_nodes != right_nodes
    assert nodes[-1] in right_nodes
    assert root not in right_nodes

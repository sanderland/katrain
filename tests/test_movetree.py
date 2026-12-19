import ast
from pathlib import Path
from types import SimpleNamespace

from pysgf import Move

from katrain.core.game import KaTrainSGF
from katrain.core.game_node import GameNode
from katrain.gui.movetree_layout import MoveTreeLayout


def test_navigation_reuses_move_tree_layout_until_invalidated():
    root = GameNode(properties={"SZ": 19})
    branches = [GameNode(parent=root, move=Move((x, 0), player="B")) for x in range(3)]
    layout = MoveTreeLayout()

    assert layout.ensure_layout(root, move_size=10, current_node=root) is True
    assert layout.ensure_layout(root, move_size=10, current_node=branches[0]) is False
    assert layout.ensure_layout(root, move_size=10, current_node=branches[0], menu_selected_node=branches[1]) is False

    # Adding a new child and navigating to it triggers recomputation automatically.
    new_branch = GameNode(parent=branches[0], move=Move((4, 0), player="W"))
    assert layout.ensure_layout(root, move_size=10, current_node=new_branch) is True
    assert new_branch in layout.move_xy_pos

    # Explicit invalidation forces recomputation on next draw.
    layout.invalidate()
    assert layout.has_layout is False
    assert layout.ensure_layout(root, move_size=10, current_node=branches[0]) is True

    # Changing move_size also triggers recomputation.
    assert layout.ensure_layout(root, move_size=14, current_node=branches[0]) is True


def test_scrolling_culls_nodes_and_edges_to_viewport():
    root = GameNode(properties={"SZ": 19})
    nodes = [root]
    parent = root
    for x in range(20):
        parent = GameNode(parent=parent, move=Move((x, 0), player="B"))
        nodes.append(parent)

    layout = MoveTreeLayout()
    layout.compute(root, move_size=10)

    left_bounds = layout.visible_bounds(view_width=60, view_height=60, scroll_x=0, scroll_y=0, move_size=10)
    left_nodes = layout.visible_nodes(left_bounds)
    left_edges = layout.visible_edges(left_bounds)
    assert nodes[0] in left_nodes
    assert nodes[-1] not in left_nodes
    assert 0 < len(left_nodes) < len(nodes)
    assert 0 < len(left_edges) < len(nodes)

    right_bounds = layout.visible_bounds(view_width=60, view_height=60, scroll_x=1, scroll_y=0, move_size=10)
    right_nodes = layout.visible_nodes(right_bounds)
    right_edges = layout.visible_edges(right_bounds)
    assert nodes[-1] in right_nodes
    assert nodes[0] not in right_nodes
    assert 0 < len(right_nodes) < len(nodes)
    assert 0 < len(right_edges) < len(nodes)


def test_long_vertical_connector_edge_stays_visible_when_endpoints_offscreen():
    root = GameNode(properties={"SZ": 19})
    top_branch = root
    for i in range(4):
        top_branch = GameNode(parent=top_branch, move=Move((i, 0), player="B"))
    # Add many sibling branches so the last branch sits far below the root.
    for row in range(1, 12):
        GameNode(parent=root, move=Move((0, row), player="B"))

    layout = MoveTreeLayout()
    layout.compute(root, move_size=10)

    # Slice the middle vertically where neither root (y=top) nor the last child (y=bottom) sits,
    # while the vertical connector x = root_x passes straight through the viewport.
    root_x, root_y = layout.move_xy_pos[root]
    mid_y = layout.height / 2
    bounds = (root_x - 10, mid_y - 10, root_x + 10, mid_y + 10)
    edges = layout.visible_edges(bounds)
    assert any(x == root_x and cy < mid_y < y for x, y, _cx, cy in edges)


def test_large_branched_sgf_reuses_layout_and_culls_viewport():
    sgf_path = Path(__file__).parent / "data" / "txwq multi branched.sgf"
    root = KaTrainSGF.parse_file(str(sgf_path))
    total_nodes = len(root.nodes_in_tree)
    assert total_nodes > 1000

    layout = MoveTreeLayout()
    assert layout.ensure_layout(root, move_size=20, current_node=root) is True
    assert len(layout.move_xy_pos) == total_nodes

    bounds = layout.visible_bounds(view_width=300, view_height=120, scroll_x=0, scroll_y=1, move_size=20)
    visible_nodes = layout.visible_nodes(bounds)
    visible_edges = layout.visible_edges(bounds)
    assert root in visible_nodes
    assert 0 < len(visible_nodes) < 200
    assert 0 < len(visible_edges) < 250

    next_node = root.children[0]
    assert layout.ensure_layout(root, move_size=20, current_node=next_node) is False
    assert next_node in layout.visible_nodes(bounds)


def test_selecting_node_inside_collapsed_shortcut_redraws_without_key_error():
    movetree_path = Path(__file__).parent.parent / "katrain" / "gui" / "widgets" / "movetree.py"
    module = ast.parse(movetree_path.read_text(encoding="utf-8"), filename=str(movetree_path))
    canvas_cls = next(n for n in module.body if isinstance(n, ast.ClassDef) and n.name == "MoveTreeCanvas")
    draw_fn_ast = next(n for n in canvas_cls.body if isinstance(n, ast.FunctionDef) and n.name == "draw_move_tree")
    namespace = {}
    exec(compile(ast.Module(body=[draw_fn_ast], type_ignores=[]), str(movetree_path), "exec"), namespace)
    draw_move_tree = namespace["draw_move_tree"]

    node_a = GameNode(properties={"SZ": 19})
    node_b = GameNode(parent=node_a, move=Move((0, 0), player="B"))
    node_c = GameNode(parent=node_b, move=Move((1, 0), player="W"))
    node_a.add_shortcut(node_c)

    scrolled_to = []
    drawn = []
    cancelled = []
    canvas = SimpleNamespace(
        SPACING=MoveTreeLayout.SPACING,
        scroll_view_widget=SimpleNamespace(
            min_height=100,
            scroll_to_pixel=lambda x, y: scrolled_to.append((x, y)),
        ),
        _layout=MoveTreeLayout(),
        menu_selected_node=None,
        _visible_redraw_trigger=SimpleNamespace(cancel=lambda: cancelled.append(True)),
        _draw_visible_tree=lambda cn, ins: drawn.append((cn, ins)),
    )

    draw_move_tree(canvas, node_b, None)
    assert node_b not in canvas.move_xy_pos
    assert node_a in canvas.move_xy_pos
    assert node_c in canvas.move_xy_pos
    assert node_a.shortcuts_to == [(node_c, node_b)]
    assert node_c.shortcut_from is node_a
    assert scrolled_to == []
    assert drawn == [(node_b, None)]
    assert len(cancelled) == 1

    draw_move_tree(canvas, node_c, None)
    assert scrolled_to == [canvas.move_xy_pos[node_c]]
    assert drawn[-1] == (node_c, None)

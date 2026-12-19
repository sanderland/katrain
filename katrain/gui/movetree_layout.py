from collections import defaultdict


class MoveTreeLayout:
    """Cached move-tree coordinates and viewport culling, independent of Kivy."""

    SPACING = 5

    def __init__(self):
        self.move_pos = {}
        self.move_xy_pos = {}
        self.children = {}
        self.width = 0.0
        self.height = 0.0
        self._root = None
        self._move_size = None

    @property
    def has_layout(self):
        return self._root is not None

    def invalidate(self):
        self._root = None

    def is_valid(self, root, move_size, current_node, menu_selected_node=None, insert_node=None):
        return (
            root is self._root
            and move_size == self._move_size
            and current_node in self.move_xy_pos
            and (menu_selected_node is None or menu_selected_node in self.move_xy_pos)
            and (insert_node is None or insert_node.parent in self.move_xy_pos)
        )

    def ensure_layout(self, root, move_size, current_node, menu_selected_node=None, insert_node=None):
        if self.is_valid(root, move_size, current_node, menu_selected_node, insert_node):
            return False
        self.compute(root, move_size)
        return True

    def compute(self, root, move_size):
        spacing = self.SPACING

        def children_with_shortcuts(move):
            shortcuts = move.shortcuts_to
            via = {v: m for m, v in shortcuts}  # children that are shortcut
            return [m if m not in via else via[m] for m in move.ordered_children]

        move_pos = {root: (0, 0)}
        stack = children_with_shortcuts(root)[::-1]
        next_y_pos = defaultdict(int)  # x pos -> max y pos
        children = defaultdict(list)  # since AI self-play etc may modify the tree between layout and draw!
        children[root] = [*stack]
        while stack:
            move = stack.pop()
            if move.shortcut_from and move.shortcut_from in move_pos:  # ignore broken shortcuts
                parent = move.shortcut_from
            else:
                parent = move.parent

            if parent:
                x = move_pos[parent][0] + 1
            else:
                x = 0
            y = max(next_y_pos[x], move_pos[parent][1])
            next_y_pos[x] = y + 1
            next_y_pos[x - 1] = max(next_y_pos[x], next_y_pos[x - 1])
            move_pos[move] = (x, y)
            children[move] = children_with_shortcuts(move)
            stack += children[move][::-1]  # stack, so push top child last to process first

        def coord_pos(coord):
            return (coord + 0.5) * (spacing + move_size) + spacing / 2

        width = coord_pos(max(x + 0.5 for x, _ in move_pos.values()))
        height = coord_pos(max(y + 0.5 for _, y in move_pos.values()))

        def xy_pos(x, y):
            return coord_pos(x), height - coord_pos(y)

        self.move_pos = move_pos
        self.move_xy_pos = {n: xy_pos(x, y) for n, (x, y) in move_pos.items()}
        self.children = children
        self.width = width
        self.height = height
        self._root = root
        self._move_size = move_size

    def visible_bounds(self, view_width, view_height, scroll_x, scroll_y, move_size):
        margin = move_size + self.SPACING
        max_scroll_x = max(0, self.width - view_width)
        max_scroll_y = max(0, self.height - view_height)
        left = scroll_x * max_scroll_x - margin
        bottom = scroll_y * max_scroll_y - margin
        return (
            left,
            bottom,
            left + view_width + 2 * margin,
            bottom + view_height + 2 * margin,
        )

    def visible_nodes(self, bounds):
        left, bottom, right, top = bounds
        return {
            node: pos for node, pos in self.move_xy_pos.items() if left <= pos[0] <= right and bottom <= pos[1] <= top
        }

    def visible_edges(self, bounds):
        left, bottom, right, top = bounds
        edges = []
        for node, (x, y) in self.move_xy_pos.items():
            for child in self.children[node]:
                cx, cy = self.move_xy_pos[child]
                vertical_visible = left <= x <= right and max(min(y, cy), bottom) <= min(max(y, cy), top)
                horizontal_visible = bottom <= cy <= top and max(min(x, cx), left) <= min(max(x, cx), right)
                if vertical_visible or horizontal_visible:
                    edges.append((x, y, cx, cy))
        return edges

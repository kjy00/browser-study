from protectedField import ProtectedField

class LineLayout:
    def __init__(self, node, parent, previous):
        self.node = node
        self.parent = parent
        self.previous = previous
        self.children = []
        self.zoom = ProtectedField()
        self.width = ProtectedField()
        self.x = ProtectedField()
        self.y = ProtectedField()
        self.height = ProtectedField()
        self.ascent = ProtectedField()
        self.descent = ProtectedField()

    def layout(self):
        self.zoom.copy(self.parent.zoom)
        self.width.copy(self.parent.width)
        self.x.copy(self.parent.x)
        if self.previous:
            prev_y = self.previous.y.read(notify=self.y)
            prev_height = self.previous.height.read(notify=self.y)
            self.y.set(prev_y + prev_height)
        else:
            self.y.copy(self.parent.y)
        for word in self.children:
            word.layout()
        if not self.children:
            self.height.set(0)
            return
        # 줄 높이와 글자 y는 자식 ascent/descent의 최댓값에 의존한다.
        self.ascent.set(max([
            -child.ascent.read(notify=self.ascent)
            for child in self.children
        ]))
        self.descent.set(max([
            child.descent.read(notify=self.descent)
            for child in self.children
        ]))
        for child in self.children:
            new_y = self.y.read(notify=child.y)
            new_y += self.ascent.read(notify=child.y)
            new_y += child.ascent.read(notify=child.y)
            child.y.set(new_y)
        max_ascent = self.ascent.read(notify=self.height)
        max_descent = self.descent.read(notify=self.height)
        self.height.set(max_ascent + max_descent)

    def should_paint(self):
        return True

    def paint(self):
        return []

    def paint_effects(self, cmds):
        return cmds

from protectedField import ProtectedField
from draw import DrawText
from fonts import get_font, linespace

class TextLayout:
    def __init__(self, node, word, parent, previous):
        self.node = node
        self.word = word
        self.parent = parent
        self.previous = previous
        self.children = []
        self.zoom = ProtectedField()
        self.x = ProtectedField()
        self.y = ProtectedField()
        self.width = ProtectedField()
        self.height = ProtectedField()
        self.font = ProtectedField()
        self.ascent = ProtectedField()
        self.descent = ProtectedField()
        node.layout_object = self
    def layout(self):
        self.zoom.copy(self.parent.zoom)
        # 글꼴이 스타일과 줌에 의존하고, 너비·높이·기준선은 그 글꼴에 의존한다.
        zoom = self.zoom.read(notify=self.font)
        node_style = self.node.style.read(notify=self.font)
        weight = node_style["font-weight"]
        style = node_style["font-style"]
        size = float(node_style["font-size"][:-2]) * 0.75 * zoom
        self.font.set(get_font(size, weight, style))
        f = self.font.read(notify=self.width)
        self.width.set(f.measureText(self.word))
        f = self.font.read(notify=self.ascent)
        self.ascent.set(f.getMetrics().fAscent * 1.25)
        f = self.font.read(notify=self.descent)
        self.descent.set(f.getMetrics().fDescent * 1.25)
        f = self.font.read(notify=self.height)
        self.height.set(linespace(f) * 1.25)
        if self.previous:
            prev_x = self.previous.x.read(notify=self.x)
            prev_font = self.previous.font.read(notify=self.x)
            prev_width = self.previous.width.read(notify=self.x)
            self.x.set(prev_x + prev_font.measureText(" ") + prev_width)
        else:
            self.x.copy(self.parent.x)
    def should_paint(self):
        return True
    def paint(self):
        color = self.node.style.get()["color"]
        return [DrawText(self.x.get(), self.y.get(), self.word, self.font.get(), color)]
    def paint_effects(self, cmds):
        return cmds

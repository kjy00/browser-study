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
        self.width = ProtectedField()
        node.layout_object = self
    def layout(self):
        self.zoom.copy(self.parent.zoom)
        # 단어 너비는 글자 스타일과 줌에 의존한다.
        node_style = self.node.style.read(notify=self.width)
        zoom = self.zoom.read(notify=self.width)
        weight = node_style["font-weight"]
        style = node_style["font-style"]
        size = float(node_style["font-size"][:-2]) * 0.75 * zoom
        self.font = get_font(size, weight, style)
        self.width.set(self.font.measureText(self.word))
        if self.previous:
            space = self.previous.font.measureText(" ")
            self.x = self.previous.x + space + self.previous.width.get()
        else:
            self.x = self.parent.x
        self.height = linespace(self.font)
    def should_paint(self):
        return True
    def paint(self):
        color = self.node.style.get()["color"]
        return [DrawText(self.x, self.y, self.word, self.font, color)]
    def paint_effects(self, cmds):
        return cmds

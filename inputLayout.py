import skia

from protectedField import ProtectedField
from draw import DrawCursor, DrawRRect, DrawText, paint_visual_effects
from fonts import get_font, linespace


INPUT_WIDTH_PX = 200
class InputLayout:
    def __init__(self, node, parent, previous):
        self.node = node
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
        zoom = self.zoom.read(notify=self.font)
        node_style = self.node.style.read(notify=self.font)
        weight = node_style["font-weight"]
        style = node_style["font-style"]
        size = float(node_style["font-size"][:-2]) * 0.75 * zoom
        self.font.set(get_font(size, weight, style))
        if self.previous:
            prev_x = self.previous.x.read(notify=self.x)
            prev_font = self.previous.font.read(notify=self.x)
            prev_width = self.previous.width.read(notify=self.x)
            self.x.set(prev_x + prev_font.measureText(" ") + prev_width)
        else:
            self.x.copy(self.parent.x)
        zoom = self.zoom.read(notify=self.width)
        self.width.set(INPUT_WIDTH_PX * zoom)
        font = self.font.read(notify=self.height)
        self.height.set(linespace(font))
        height = self.height.read(notify=self.ascent)
        self.ascent.set(-height)
        self.descent.set(0)

    def self_rect(self):
        x = self.x.get()
        y = self.y.get()
        return skia.Rect.MakeLTRB(
            x, y, x + self.width.get(), y + self.height.get())

    def should_paint(self):
        return True

    def paint(self):
        cmds = []
        node_style = self.node.style.get()
        bgcolor = node_style.get("background-color", "transparent")
        if bgcolor != "transparent":
            radius = float(node_style.get("border-radius", "0px")[:-2])
            cmds.append(DrawRRect(self.self_rect(), radius, bgcolor))
        if self.node.tag == "input":
            text = self.node.attributes.get("value", "")
        elif self.node.tag == "button":
            from blockLayout import Text
            if len(self.node.children) == 1 and isinstance(self.node.children[0], Text):
                text = self.node.children[0].text
            else:
                print("Ignoring HTML contents inside button")
                text = ""
        color = self.node.style.get()["color"]
        font = self.font.get()
        cmds.append(DrawText(self.x.get(), self.y.get(), text, font, color))
        if self.node.is_focused and self.node.tag == "input":
            cmds.append(DrawCursor(self, font.measureText(text)))
        return cmds

    def paint_effects(self, cmds):
        return paint_visual_effects(self.node, cmds, self.self_rect())

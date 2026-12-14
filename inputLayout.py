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
        self.width = ProtectedField()
        node.layout_object = self

    def layout(self):
        self.zoom.copy(self.parent.zoom)
        zoom = self.zoom.read(notify=self.width)
        node_style = self.node.style.get()
        weight = node_style["font-weight"]
        style = node_style["font-style"]
        size = float(node_style["font-size"][:-2]) * 0.75 * zoom
        self.font = get_font(size, weight, style)
        self.width.set(INPUT_WIDTH_PX * zoom)
        if self.previous:
            space = self.previous.font.measureText(" ")
            self.x = self.previous.x + space + self.previous.width.get()
        else:
            self.x = self.parent.x
        self.height = linespace(self.font)

    def self_rect(self):
        return skia.Rect.MakeLTRB(
            self.x, self.y, self.x + self.width.get(), self.y + self.height)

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
        cmds.append(DrawText(self.x, self.y, text, self.font, color))
        if self.node.is_focused and self.node.tag == "input":
            cmds.append(DrawCursor(self, self.font.measureText(text)))
        return cmds

    def paint_effects(self, cmds):
        return paint_visual_effects(self.node, cmds, self.self_rect())

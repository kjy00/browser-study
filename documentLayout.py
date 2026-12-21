from constants import HSTEP, VSTEP
from blockLayout import BlockLayout
from protectedField import ProtectedField


class DocumentLayout:
    def __init__(self, node, width: int):
        self.node = node
        self.parent = None
        self.children = []
        self.zoom = ProtectedField()
        self.width = ProtectedField()
        self.x = ProtectedField()
        self.y = ProtectedField()
        self.height = ProtectedField()
    def layout(self, width=None, zoom=1):
        # 너비가 바뀌면(창 크기) 같은 객체에 다시 넣고, 자식 블록은 새로 만들지 않는다.
        self.zoom.set(zoom)
        if width is not None:
            self.width.set(width - 2 * HSTEP)
        if not self.children:
            child = BlockLayout(self.node, self, None)
        else:
            child = self.children[0]
        self.children = [child]
        self.x.set(HSTEP)
        self.y.set(VSTEP)
        child.layout()
        self.height.copy(child.height)
    def should_paint(self):
        return True
    def paint(self):
        return []
    def paint_effects(self, cmds):
        return cmds

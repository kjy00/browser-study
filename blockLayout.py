import skia

from draw import DrawCursor, DrawRRect, paint_visual_effects
from fonts import get_font
from protectedField import ProtectedField
from inputLayout import INPUT_WIDTH_PX, InputLayout
from lineLayout import LineLayout
from textLayout import TextLayout



SELF_CLOSING_TAGS = [
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
]

BLOCK_ELEMENTS = [
    "html", "body", "article", "section","nav", "aside",
    "h1", "h2", "h3", "h4", "h5", "h6", "hgroup", "header",
    "footer", "address", "p", "hr", "pre", "blockquote",
    "ol", "ul", "menu", "li", "dl", "dt", "dd", "figure",
    "figcaption", "main", "div", "table", "form", "fieldset",
    "legend", "details", "summary"
]

def is_block_node(node):
    return isinstance(node, Element) and node.tag in BLOCK_ELEMENTS

def layout_children(layout_object):
    children = layout_object.children
    if isinstance(children, ProtectedField):
        return children.get()
    return children

def paint_tree(layout_object, display_list):
    cmds = []
    if layout_object.should_paint():
        cmds = layout_object.paint()
    for child in layout_children(layout_object):
        paint_tree(child, cmds)
    # 시각 효과는 자식까지 그린 뒤에, 그 요소 전체에 씌운다.
    if layout_object.should_paint():
        cmds = layout_object.paint_effects(cmds)
    display_list.extend(cmds)



class Text:
    def __init__(self, text: str, parent):
        self.parent = parent
        self.text = text
        self.children = []
        self.is_focused = False
        self.style = ProtectedField()
        self.animations = {}
        self.blend_op = None
        self.layout_object = None
    def __repr__(self):
        return repr(self.text)


class Element:
    def __init__(self, tag: str, attributes, parent):
        self.tag = tag
        self.children = []
        self.parent = parent
        self.attributes = attributes
        self.is_focused = False
        self.style = ProtectedField()
        self.animations = {}
        self.blend_op = None
        self.layout_object = None
    def __repr__(self):
        return "<" + self.tag + ">"

class HTMLParser:
    HEAD_TAGS = [
        "base", "basefont", "bgsound", "noscript",
        "link", "meta", "title", "style", "script",
    ]
    def __init__(self, body):
        self.body = body
        self.unfinished = []

    def add_text(self, text):
        if text.isspace(): return
        self.implicit_tags(None)
        parent = self.unfinished[-1]
        node = Text(text, parent)
        parent.children.append(node)
        
    def add_tag(self, tag):
        tag, attributes = self.get_attributes(tag)
        if tag.startswith("!"): return
        self.implicit_tags(tag)
        if tag.startswith("/"):
            if len(self.unfinished) == 1:
                return
            name = tag[1:]
            if name not in [node.tag for node in self.unfinished]:
                return
            reopen = []
            while self.unfinished[-1].tag != name:
                node = self.unfinished.pop()
                self.unfinished[-1].children.append(node)
                reopen.append(node)
            node = self.unfinished.pop()
            self.unfinished[-1].children.append(node)
            while reopen:
                old = reopen.pop()
                parent = self.unfinished[-1]
                self.unfinished.append(Element(old.tag, old.attributes, parent))
        elif tag in SELF_CLOSING_TAGS:
            parent = self.unfinished[-1]
            node = Element(tag, attributes, parent)
            parent.children.append(node)
        else:
            parent = self.unfinished[-1] if self.unfinished else None
            node = Element(tag, attributes, parent)
            self.unfinished.append(node)

    def finish(self):
        if not self.unfinished:
            self.implicit_tags(None)
        while len(self.unfinished) > 1:
            node = self.unfinished.pop()
            parent = self.unfinished[-1]
            parent.children.append(node)
        return self.unfinished.pop()

    def parse(self):
        buffer = ""
        in_tag = False
        for c in self.body:
            if c == "<":
                in_tag = True
                if buffer:
                    self.add_text(buffer)
                buffer = ""
            elif c == ">":
                in_tag = False
                self.add_tag(buffer)
                buffer = ""
            else:
                buffer += c
        if not in_tag and buffer:
            self.add_text(buffer)
        return self.finish()

    def implicit_tags(self, tag):
        while True:
            open_tags = [node.tag for node in self.unfinished]
            if open_tags == [] and tag != "html":
                self.add_tag("html")
            elif open_tags == ["html"] and tag not in ["head", "body", "/html"]:
                if tag in self.HEAD_TAGS:
                    self.add_tag("head")
                else:
                    self.add_tag("body")
            elif open_tags == ["html", "head"] and tag not in ["/head"] + self.HEAD_TAGS:
                self.add_tag("/head")
            else:
                break

    def get_attributes(self, text):
        # 따옴표 안의 공백은 속성 값을 나누지 않는다. transform 값에 공백이 있다.
        parts = []
        current = ""
        quote = None
        for ch in text:
            if quote:
                current += ch
                if ch == quote:
                    quote = None
            elif ch in "\"'":
                quote = ch
                current += ch
            elif ch.isspace():
                if current:
                    parts.append(current)
                    current = ""
            else:
                current += ch
        if current:
            parts.append(current)
        tag = parts[0].casefold()
        attributes = {}
        for attr_pair in parts[1:]:
            if "=" in attr_pair:
                key, value = attr_pair.split("=", 1)
                if len(value) > 2 and value[0] in ["'", "\""]:
                    value = value[1:-1]
                attributes[key.casefold()] = value
            else:
                attributes[attr_pair.casefold()] = ""
        return tag, attributes

def print_tree(node, indent=0):
    print(" " * indent, node)
    for child in node.children:
        print_tree(child, indent + 2)

class BlockLayout:
    def __init__(self, nodes, parent, previous):
        self.nodes = nodes
        if not isinstance(self.nodes, list):
            self.nodes = [self.nodes]
        self.parent = parent
        self.previous = previous
        # 자식 레이아웃 목록. 요소의 자식이 바뀌면 mark되고, set으로 다시 채운다.
        self.children = ProtectedField()
        self.zoom = ProtectedField()
        self.width = ProtectedField()
        self.x = ProtectedField()
        self.y = ProtectedField()
        self.height = ProtectedField()
        self.temp_children = None
        for node in self.nodes:
            node.layout_object = self

    def self_rect(self):
        x = self.x.get()
        y = self.y.get()
        return skia.Rect.MakeLTRB(x, y,
            x + self.width.get(), y + self.height.get())

    def paint(self):
        assert not self.children.dirty
        cmds = []
        if len(self.nodes) != 1:
            return cmds
        node = self.nodes[0]
        style = node.style.get()
        bgcolor = style.get("background-color", "transparent")
        if bgcolor != "transparent":
            radius = float(style.get("border-radius", "0px")[:-2])
            cmds.append(DrawRRect(self.self_rect(), radius, bgcolor))
        if isinstance(node, Element) and node.is_focused \
                and "contenteditable" in node.attributes:
            from cssParser import tree_to_list
            text_nodes = [
                t for t in tree_to_list(self, [])
                if isinstance(t, TextLayout)
            ]
            if text_nodes:
                cmds.append(DrawCursor(text_nodes[-1], text_nodes[-1].width.get()))
            else:
                cmds.append(DrawCursor(self, 0))
        return cmds

    def paint_effects(self, cmds):
        # 노드가 하나인 요소만 자신의 효과를 갖는다. 익명 블록은 그대로 둔다.
        if len(self.nodes) == 1 and isinstance(self.nodes[0], Element):
            return paint_visual_effects(self.nodes[0], cmds, self.self_rect())
        return cmds

    def should_paint(self):
        return isinstance(self.nodes[0], Text) or (self.nodes[0].tag != "input" and self.nodes[0].tag != "button")

    def layout_mode(self):
        if len(self.nodes) > 1:
            # node가 여러개인 경우 inline 모드만 들어오도록 구현한다.
            return "inline"
        if isinstance(self.nodes[0], Text):
            return "inline"
        elif any(isinstance(child, Element) \
            and child.tag in BLOCK_ELEMENTS for child in self.nodes[0].children):
            return "block"
        elif self.nodes[0].children or self.nodes[0].tag == "input":
            return "inline"
        else:
            return "block"

    def layout(self):
        self.zoom.copy(self.parent.zoom)
        self.width.copy(self.parent.width)
        mode = self.layout_mode()
        self.x.copy(self.parent.x)
        if self.previous:
            prev_y = self.previous.y.read(notify=self.y)
            prev_height = self.previous.height.read(notify=self.y)
            self.y.set(prev_y + prev_height)
        else:
            self.y.copy(self.parent.y)
        if mode == "block":
            # 자식 목록이 그대로면 블록 객체를 다시 만들지 않는다.
            if self.children.dirty:
                children = []
                previous = None
                inline_buffer = []
                run_in = None
                for child in self.nodes[0].children:
                    if not is_block_node(child): #inline tag인 경우
                        if run_in: #대기 중인 run-in은 인라인 흐름 맨 앞에 합류시킨다
                            inline_buffer.append(run_in)
                            run_in = None
                        inline_buffer.append(child)
                    else: #block tag인 경우
                        if inline_buffer: #inline buffer에 쌓인 inline tag를 처리
                            next = BlockLayout(inline_buffer, self, previous)
                            children.append(next)
                            inline_buffer = []
                            previous = next
                        if child.tag == "h6":
                            run_in = child
                            continue
                        if run_in:
                            next = BlockLayout([run_in, child], self, previous)
                            run_in = None
                        else:
                            next = BlockLayout(child, self, previous)
                        children.append(next)
                        previous = next
                if inline_buffer: #남은 inline tag를 처리
                    next = BlockLayout(inline_buffer, self, previous)
                    children.append(next)
                    inline_buffer = []
                if run_in:
                    next = BlockLayout(run_in, self, previous)
                    children.append(next)
                    run_in = None
                self.children.set(children)
        else:
            # 줄은 children이 더러울 때만 다시 만든다. 너비·줌·스타일을 읽은 기록이 그 표시를 켠다.
            if self.children.dirty:
                self.temp_children = []
                self.cursor_x = 0
                self.new_line()
                self.recurse(self.nodes)
                self.children.set(self.temp_children)
                self.temp_children = None
        for child in self.children.get():
            child.layout()
        # 높이는 자식 높이를 더한 값이다. 자식 목록이나 자식 높이가 바뀌면 다시 계산한다.
        children = self.children.read(notify=self.height)
        new_height = sum([
            child.height.read(notify=self.height)
            for child in children
        ])
        self.height.set(new_height)

    def recurse(self, tree):
        for node in tree:
            if isinstance(node, Text):
                for word in node.text.split():
                    self.word(node, word)
            else:
                if node.tag == "br":
                    self.new_line()
                elif node.tag == "input" or node.tag == "button":
                    self.input(node)
                self.recurse(node.children)

    def input(self, node):
        zoom = self.zoom.read(notify=self.children)
        node_style = node.style.read(notify=self.children)
        width = self.width.read(notify=self.children)
        w = INPUT_WIDTH_PX * zoom
        if self.cursor_x + w > width:
            self.new_line()
        line = self.temp_children[-1]
        previous_word = line.children[-1] if line.children else None
        input = InputLayout(node, line, previous_word)
        line.children.append(input)

        weight = node_style["font-weight"]
        style = node_style["font-style"]
        size = float(node_style["font-size"][:-2]) * 0.75 * zoom
        font = get_font(size, weight, style)
        self.cursor_x += w + font.measureText(" ")

    def word(self, node, word):
        zoom = self.zoom.read(notify=self.children)
        node_style = node.style.read(notify=self.children)
        width = self.width.read(notify=self.children)
        weight = node_style["font-weight"]
        style = node_style["font-style"]
        size = float(node_style["font-size"][:-2]) * 0.75 * zoom
        font = get_font(size, weight, style)
        w = font.measureText(word)
        if self.cursor_x + w > width:
            self.new_line()
        line = self.temp_children[-1]
        previous_word = line.children[-1] if line.children else None
        text = TextLayout(node, word, line, previous_word)
        line.children.append(text)
        self.cursor_x += w + font.measureText(" ")

    def new_line(self):
        self.cursor_x = 0
        last_line = self.temp_children[-1] if self.temp_children else None
        new_line = LineLayout(self.nodes[0], self, last_line)
        self.temp_children.append(new_line)

def mark_children_dirty(node):
    # 요소의 자식이 바뀌면, 그 요소를 배치한 블록의 children을 다시 계산해야 한다.
    obj = node.layout_object
    if obj is None:
        return
    while not isinstance(obj, BlockLayout):
        obj = obj.parent
        if obj is None:
            return
    obj.children.mark()

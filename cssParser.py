from blockLayout import Element, ProtectedField

INHERITED_PROPERTIES = {
    "font-size": "16px",
    "font-style": "normal",
    "font-weight": "normal",
    "color": "black",
}

def tree_to_list(tree, list):
    list.append(tree)
    children = tree.children
    if isinstance(children, ProtectedField):
        children = children.get()
    for child in children:
        tree_to_list(child, list)
    return list

# HTML 트리를 재귀로 돌면서 style 속성을 파싱 후 딕셔너리 형태로 저장
def style(node, rules, tab):
    # 스타일이 그대로면 이 노드는 건너뛴다. 자식은 따로 더러워졌을 수 있어서 계속 내려간다.
    if node.style.dirty:
        old_style = node.style.value
        new_style = {}
        for property, default_value in INHERITED_PROPERTIES.items():
            if node.parent:
                parent_style = node.parent.style.read(notify=node.style)
                new_style[property] = parent_style[property]
            else:
                new_style[property] = default_value
        for selector, body in rules:
            if not selector.matches(node): continue
            for property, value in body.items():
                new_style[property] = value
        if isinstance(node, Element) and "style" in node.attributes:
            pairs = CSSParser(node.attributes["style"]).body()
            for property, value in pairs.items():
                new_style[property] = value
        if new_style["font-size"].endswith("%"):
            if node.parent:
                parent_font_size = node.parent.style.read(notify=node.style)["font-size"]
            else:
                parent_font_size = INHERITED_PROPERTIES["font-size"]
            node_pct = float(new_style["font-size"][:-1]) / 100
            parent_px = float(parent_font_size[:-2])
            new_style["font-size"] = str(node_pct * parent_px) + "px"
        if old_style:
            transitions = diff_styles(old_style, new_style)
            for property, (old_value, new_value, num_frames) in transitions.items():
                if property == "opacity":
                    tab.set_needs_render()
                    animation = NumericAnimation(old_value, new_value, num_frames)
                    node.animations[property] = animation
                    new_style[property] = animation.animate()
        node.style.set(new_style)
    for child in node.children:
        style(child, rules, tab)

def parse_transition(value):
    properties = {}
    if not value:
        return properties
    from browser import REFRESH_RATE_SEC
    for item in value.split(","):
        property, duration = item.split(" ", 1)
        frames = int(float(duration[:-1]) / REFRESH_RATE_SEC)
        properties[property] = frames
    return properties

def diff_styles(old_style, new_style):
    transitions = {}
    for property, num_frames in parse_transition(new_style.get("transition")).items():
        if property not in old_style: continue
        if property not in new_style: continue
        old_value = old_style[property]
        new_value = new_style[property]
        if old_value == new_value: continue
        transitions[property] = (old_value, new_value, num_frames)
    return transitions

class NumericAnimation:
    def __init__(self, old_value, new_value, num_frames):
        self.old_value = float(old_value)
        self.new_value = float(new_value)
        self.num_frames = num_frames
        self.frame_count = 1
        self.change_per_frame = (self.new_value - self.old_value) / num_frames

    def animate(self):
        self.frame_count += 1
        if self.frame_count >= self.num_frames:
            return
        return str(self.old_value + self.change_per_frame * self.frame_count)

def cascade_priority(rule): 
    selector, body = rule
    return selector.priority

class CSSParser:
    def __init__(self, s):
        self.s = s
        self.i = 0

    def whitespace(self):
        while self.i < len(self.s) and self.s[self.i].isspace():
            self.i += 1

    def word(self):
        start = self.i
        while self.i < len(self.s):
            if self.s[self.i].isalnum() or self.s[self.i] in "#-.%":
                self.i += 1
            else:
                break
        if not (self.i > start):
            raise Exception("Parsing error")
        return self.s[start:self.i]

    def literal(self, literal):
        if not (self.i < len(self.s) and self.s[self.i] == literal):
            raise Exception("Parsing error")
        self.i += 1

    def until_chars(self, chars):
        start = self.i
        while self.i < len(self.s) and self.s[self.i] not in chars:
            self.i += 1
        return self.s[start:self.i]

    def pair(self, until):
        prop = self.word()
        self.whitespace()
        self.literal(":")
        self.whitespace()
        val = self.until_chars(until)
        return prop.casefold(), val.strip()

    def body(self):
        pairs = {}
        while self.i < len(self.s) and self.s[self.i] != "}":
            try:
                prop, val = self.pair([";", "}"])
                pairs[prop] = val
                self.whitespace()
                self.literal(";")
                self.whitespace()
            except Exception:
                why = self.ignore_until([";", "}"])
                if why == ";":
                    self.literal(";")
                    self.whitespace()
                else:
                    break
        return pairs
    
    def ignore_until(self, chars):
        while self.i < len(self.s):
            if self.s[self.i] in chars:
                return self.s[self.i]
            else:
                self.i += 1
        return None
    
    def selector(self):
        selectors = [TagSelector(self.word().casefold())]
        self.whitespace()
        while self.i < len(self.s) and self.s[self.i] != "{":
            tag = self.word()
            selectors.append(TagSelector(tag.casefold()))
            self.whitespace()
        if len(selectors) == 1:
            return selectors[0]
        return DescendantSelector(selectors)

    def parse(self):
        rules = []
        while self.i <len(self.s):
            try:
                self.whitespace()
                selector = self.selector()
                self.literal("{")
                self.whitespace()
                body = self.body()
                rules.append((selector, body))
            except Exception:
                why = self.ignore_until(["}"])
                if why == "}":
                    self.literal("}")
                    self.whitespace()
                else:
                    break
        return rules

class TagSelector:
    def __init__(self, tag):
        self.tag = tag
        self.priority = 1
    def matches(self, node):
        return isinstance(node, Element) and self.tag == node.tag

class DescendantSelector:
    def __init__(self, selectors):
        self.selectors = selectors
        self.priority = sum(selector.priority for selector in selectors)
    def matches(self, node):
        remaining = self.selectors.copy()
        if not remaining.pop().matches(node):
            return False
        while node.parent and remaining:
            node = node.parent
            if remaining[-1].matches(node):
                remaining.pop()
        return not remaining

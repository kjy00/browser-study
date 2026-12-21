import skia

from protectedField import ProtectedField

NAMED_COLORS = {
    "black": "#000000",
    "gray": "#808080",
    "white": "#ffffff",
    "red": "#ff0000",
    "green": "#00ff00",
    "blue": "#0000ff",
    "lightblue": "#add8e6",
    "lightgreen": "#90ee90",
    "orange": "#ffa500",
    "orangered": "#ff4500",
}

# 합성 레이어 둘레를 빨간 선으로 보여 준다. 평소에는 끈다.
SHOW_COMPOSITED_LAYER_BORDERS = False

def parse_color(color):
    if color.startswith("#") and len(color) == 7:
        r = int(color[1:3], 16)
        g = int(color[3:5], 16)
        b = int(color[5:7], 16)
        return skia.Color(r, g, b)
    elif color.startswith("#") and len(color) == 9:
        r = int(color[1:3], 16)
        g = int(color[3:5], 16)
        b = int(color[5:7], 16)
        a = int(color[7:9], 16)
        return skia.Color(r, g, b, a)
    elif color in NAMED_COLORS:
        return parse_color(NAMED_COLORS[color])
    else:
        return skia.ColorBLACK

def parse_blend_mode(blend_mode_str):
    if blend_mode_str == "multiply":
        return skia.BlendMode.kMultiply
    elif blend_mode_str == "difference":
        return skia.BlendMode.kDifference
    elif blend_mode_str == "destination-in":
        return skia.BlendMode.kDstIn
    elif blend_mode_str == "source-over":
        return skia.BlendMode.kSrcOver
    else:
        return skia.BlendMode.kSrcOver

def parse_transform(transform_str):
    if transform_str.find("translate(") < 0:
        return None
    left_paren = transform_str.find("(")
    right_paren = transform_str.find(")")
    parts = transform_str[left_paren + 1:right_paren].split(",")
    if len(parts) != 2:
        return None
    return (float(parts[0].strip()[:-2]), float(parts[1].strip()[:-2]))

def map_translation(rect, translation, reversed=False):
    if not translation:
        return rect
    (x, y) = translation
    matrix = skia.Matrix()
    if reversed:
        matrix.setTranslate(-x, -y)
    else:
        matrix.setTranslate(x, y)
    return matrix.mapRect(rect)

class PaintCommand:
    def __init__(self, rect):
        self.rect = rect
        self.children = []

class VisualEffect:
    def __init__(self, rect, children, node=None):
        self.rect = rect.makeOffset(0.0, 0.0)
        self.children = children
        for child in self.children:
            self.rect.join(child.rect)
        self.node = node
        self.needs_compositing = any([
            child.needs_compositing for child in self.children
            if isinstance(child, VisualEffect)
        ])

class DrawText(PaintCommand):
    def __init__(self, x1, y1, text, font, color):
        super().__init__(skia.Rect.MakeLTRB(
            x1, y1,
            x1 + font.measureText(text),
            y1 - font.getMetrics().fAscent + font.getMetrics().fDescent))
        self.text = text
        self.font = font
        self.color = color

    def __repr__(self):
        return "DrawText(text={})".format(self.text)

    def execute(self, canvas):
        paint = skia.Paint(
            AntiAlias=True,
            Color=parse_color(self.color),
        )
        baseline = self.rect.top() - self.font.getMetrics().fAscent
        canvas.drawString(self.text, float(self.rect.left()),
            baseline, self.font, paint)

class DrawRect(PaintCommand):
    def __init__(self, rect, color):
        super().__init__(rect)
        self.color = color

    def __repr__(self):
        return ("DrawRect(top={} left={} " +
            "bottom={} right={} color={})").format(
            self.rect.top(), self.rect.left(),
            self.rect.bottom(), self.rect.right(), self.color)

    def execute(self, canvas):
        paint = skia.Paint(
            Color=parse_color(self.color),
        )
        canvas.drawRect(self.rect, paint)

class DrawRRect(PaintCommand):
    def __init__(self, rect, radius, color):
        super().__init__(rect)
        self.rrect = skia.RRect.MakeRectXY(rect, radius, radius)
        self.color = color

    def __repr__(self):
        return "DrawRRect(color={})".format(self.color)

    def execute(self, canvas):
        paint = skia.Paint(
            Color=parse_color(self.color),
        )
        canvas.drawRRect(self.rrect, paint)

class DrawOutline(PaintCommand):
    def __init__(self, rect, color, thickness):
        super().__init__(rect)
        self.color = color
        self.thickness = thickness

    def __repr__(self):
        return "DrawOutline(color={})".format(self.color)

    def execute(self, canvas):
        paint = skia.Paint(
            Color=parse_color(self.color),
            StrokeWidth=self.thickness,
            Style=skia.Paint.kStroke_Style,
        )
        canvas.drawRect(self.rect, paint)

class DrawLine(PaintCommand):
    def __init__(self, x1, y1, x2, y2, color, thickness):
        super().__init__(skia.Rect.MakeLTRB(x1, y1, x2, y2))
        self.color = color
        self.thickness = thickness

    def __repr__(self):
        return "DrawLine(color={})".format(self.color)

    def execute(self, canvas):
        path = skia.Path().moveTo(self.rect.left(), self.rect.top()) \
            .lineTo(self.rect.right(), self.rect.bottom())
        paint = skia.Paint(
            Color=parse_color(self.color),
            StrokeWidth=self.thickness,
            Style=skia.Paint.kStroke_Style,
        )
        canvas.drawPath(path, paint)

def DrawCursor(elt, offset):
    # 포커스된 입력의 끝, 또는 contenteditable의 마지막 글자 뒤에 세로 커서를 그린다.
    x = elt.x.get() + offset
    y = elt.y.get()
    return DrawLine(x, y, x, y + elt.height.get(), "red", 1)

class Blend(VisualEffect):
    # opacity와 mix-blend-mode를 한 레이어에서 같이 적용한다.
    # 효과가 없으면 레이어를 만들지 않는다.
    def __init__(self, opacity, blend_mode, node, children):
        super().__init__(skia.Rect.MakeEmpty(), children, node)
        self.opacity = opacity
        self.blend_mode = blend_mode
        self.should_save = self.blend_mode or self.opacity < 1
        if self.should_save:
            self.needs_compositing = True
        self.children = children
        self.rect = skia.Rect.MakeEmpty()
        for cmd in self.children:
            self.rect.join(cmd.rect)

    def __repr__(self):
        args = ""
        if self.opacity < 1:
            args += ", opacity={}".format(self.opacity)
        if self.blend_mode:
            args += ", blend_mode={}".format(self.blend_mode)
        if not args:
            args = ", <no-op>"
        return "Blend({})".format(args[2:])

    def execute(self, canvas):
        paint = skia.Paint(
            Alphaf=self.opacity,
            BlendMode=parse_blend_mode(self.blend_mode),
        )
        if self.should_save:
            canvas.saveLayer(None, paint)
        for cmd in self.children:
            cmd.execute(canvas)
        if self.should_save:
            canvas.restore()

    def map(self, rect):
        if self.children and \
                isinstance(self.children[-1], Blend) and \
                self.children[-1].blend_mode == "destination-in":
            bounds = rect.makeOffset(0.0, 0.0)
            bounds.intersect(self.children[-1].rect)
            return bounds
        return rect

    def unmap(self, rect):
        return rect

    def clone(self, child):
        return Blend(self.opacity, self.blend_mode, self.node, [child])

class Transform(VisualEffect):
    def __init__(self, translation, rect, node, children):
        super().__init__(rect, children, node)
        self.self_rect = rect
        self.translation = translation

    def execute(self, canvas):
        if self.translation:
            (x, y) = self.translation
            canvas.save()
            canvas.translate(x, y)
        for cmd in self.children:
            cmd.execute(canvas)
        if self.translation:
            canvas.restore()

    def map(self, rect):
        return map_translation(rect, self.translation)

    def unmap(self, rect):
        return map_translation(rect, self.translation, True)

    def clone(self, child):
        return Transform(self.translation, self.self_rect, self.node, [child])

    def __repr__(self):
        if self.translation:
            (x, y) = self.translation
            return "Transform(translate({}, {}))".format(x, y)
        return "Transform(<no-op>)"

class DrawCompositedLayer(PaintCommand):
    def __init__(self, composited_layer):
        self.composited_layer = composited_layer
        super().__init__(self.composited_layer.composited_bounds())

    def execute(self, canvas):
        layer = self.composited_layer
        if not layer.surface:
            return
        bounds = layer.composited_bounds()
        layer.surface.draw(canvas, bounds.left(), bounds.top())

    def __repr__(self):
        return "DrawCompositedLayer()"

def local_to_absolute(display_item, rect):
    while display_item.parent:
        rect = display_item.parent.map(rect)
        display_item = display_item.parent
    return rect

def absolute_to_local(display_item, rect):
    parent_chain = []
    while display_item.parent:
        parent_chain.append(display_item.parent)
        display_item = display_item.parent
    for parent in reversed(parent_chain):
        rect = parent.unmap(rect)
    return rect

def _field(value):
    return value.get() if isinstance(value, ProtectedField) else value

def absolute_bounds_for_obj(obj):
    rect = skia.Rect.MakeXYWH(
        _field(obj.x), _field(obj.y), _field(obj.width), _field(obj.height))
    cur = getattr(obj, "node", None)
    if not hasattr(cur, "style") and getattr(obj, "nodes", None):
        nodes = obj.nodes if isinstance(obj.nodes, list) else [obj.nodes]
        cur = nodes[0] if len(nodes) == 1 else None
    while cur is not None and hasattr(cur, "style"):
        rect = map_translation(rect, parse_transform(
            cur.style.get().get("transform", "")))
        cur = cur.parent
    return rect

def paint_visual_effects(node, cmds, rect):
    # 요소 전체의 명령에 투명도, 블렌드, overflow:clip, transform을 씌운다.
    style = node.style.get()
    opacity = float(style.get("opacity", "1.0"))
    blend_mode = style.get("mix-blend-mode")
    translation = parse_transform(style.get("transform", ""))
    if style.get("overflow", "visible") == "clip":
        border_radius = float(style.get("border-radius", "0px")[:-2])
        if not blend_mode:
            blend_mode = "source-over"
        cmds.append(Blend(1.0, "destination-in", None, [
            DrawRRect(rect, border_radius, "white")
        ]))
    blend_op = Blend(opacity, blend_mode, node, cmds)
    node.blend_op = blend_op
    return [Transform(translation, rect, node, [blend_op])]

import ctypes
import math
import sys
import threading
import time
import urllib.parse
from JSContext import JSContext
import OpenGL.GL
import sdl2
import skia

from constants import (
    HEIGHT,
    SCROLLBAR_MIN_HEIGHT,
    SCROLLBAR_WIDTH,
    SCROLL_STEP,
    VSTEP,
    WIDTH,
)
from chrome import NEW_TAB_URL, Chrome
from cssParser import CSSParser, cascade_priority, style, tree_to_list
from documentLayout import DocumentLayout
from blockLayout import (
    Element,
    HTMLParser,
    Text,
    mark_children_dirty,
    paint_tree,
    print_tree,
)
from draw import (
    SHOW_COMPOSITED_LAYER_BORDERS,
    Blend,
    DrawCompositedLayer,
    DrawOutline,
    DrawRect,
    PaintCommand,
    absolute_bounds_for_obj,
    absolute_to_local,
    local_to_absolute,
)
from url import URL

DEFAULT_STYLE_SHEET = CSSParser(open("browser.css").read()).parse()

class MeasureTime:
    # chrome://tracing 이 읽는 형식으로, 각 작업의 시작과 끝을 기록한다.
    def __init__(self):
        self.lock = threading.Lock()
        self.thread_names = {}
        self.file = open("browser.trace", "w")
        self.file.write('{"traceEvents": [')
        ts = time.time() * 1000000
        self.file.write(
            '{ "name": "process_name",' +
            '"ph": "M",' +
            '"ts": ' + str(ts) + ',' +
            '"pid": 1, "cat": "__metadata",' +
            '"args": {"name": "Browser"}}')
        self.file.flush()

    def _remember_thread(self, thread):
        if thread.ident is not None:
            self.thread_names[thread.ident] = thread.name

    def remember_threads(self):
        # 창을 닫으면 메인 스레드가 끝나므로, 이름을 그때 남겨 둔다.
        self.lock.acquire(blocking=True)
        for thread in threading.enumerate():
            self._remember_thread(thread)
        self.lock.release()

    def time(self, name):
        ts = time.time() * 1000000
        tid = threading.get_ident()
        self.lock.acquire(blocking=True)
        self._remember_thread(threading.current_thread())
        self.file.write(
            ', { "ph": "B", "cat": "_",' +
            '"name": "' + name + '",' +
            '"ts": ' + str(ts) + ',' +
            '"pid": 1, "tid": ' + str(tid) + '}')
        self.file.flush()
        self.lock.release()

    def stop(self, name):
        ts = time.time() * 1000000
        tid = threading.get_ident()
        self.lock.acquire(blocking=True)
        self._remember_thread(threading.current_thread())
        self.file.write(
            ', { "ph": "E", "cat": "_",' +
            '"name": "' + name + '",' +
            '"ts": ' + str(ts) + ',' +
            '"pid": 1, "tid": ' + str(tid) + '}')
        self.file.flush()
        self.lock.release()

    def finish(self):
        self.lock.acquire(blocking=True)
        for thread in threading.enumerate():
            self._remember_thread(thread)
        for tid, name in self.thread_names.items():
            safe = name.replace("\\", "\\\\").replace('"', '\\"')
            self.file.write(
                ', { "ph": "M", "name": "thread_name",' +
                '"pid": 1, "tid": ' + str(tid) + ',' +
                '"args": { "name": "' + safe + '"}}')
        self.file.write(']}')
        self.file.close()
        self.lock.release()
# 화면을 다시 그리는 간격. 초당 약 30프레임이다.
REFRESH_RATE_SEC = .033

class Task:
    # 나중에 실행할 함수와 인자. 지금 당장 부르지 않는다.
    def __init__(self, task_code, *args):
        self.task_code = task_code
        self.args = args

    def run(self):
        self.task_code(*self.args)
        self.task_code = None
        self.args = None


class TaskRunner:
    # 탭마다 하나씩. 이 스레드가 스크립트, 로딩, 레이아웃을 실행한다.
    def __init__(self, tab):
        self.tab = tab
        self.tasks = []
        self.needs_quit = False
        # 브라우저 스레드와 이 스레드가 이 리스트를 동시에 건드리지 않게 한다.
        self.condition = threading.Condition()
        self.main_thread = threading.Thread(target=self.run, name="Main thread")

    def start_thread(self):
        self.main_thread.start()

    def schedule_task(self, task):
        self.condition.acquire(blocking=True)
        self.tasks.append(task)
        self.condition.notify_all()
        self.condition.release()

    def clear_pending_tasks(self):
        self.condition.acquire(blocking=True)
        self.tasks.clear()
        self.condition.release()

    def set_needs_quit(self):
        self.condition.acquire(blocking=True)
        self.needs_quit = True
        self.condition.notify_all()
        self.condition.release()

    def run(self):
        while True:
            self.condition.acquire(blocking=True)
            needs_quit = self.needs_quit
            self.condition.release()
            if needs_quit:
                return
            task = None
            self.condition.acquire(blocking=True)
            if len(self.tasks) > 0:
                task = self.tasks.pop(0)
            self.condition.release()
            if task:
                task.run()
            self.condition.acquire(blocking=True)
            if len(self.tasks) == 0 and not self.needs_quit:
                self.condition.wait()
            self.condition.release()

class CommitData:
    # 메인 스레드가 브라우저 스레드에 넘기는 화면 정보. 넘긴 뒤에는 메인 스레드가 고치지 않는다.
    def __init__(self, url, scroll, height, display_list, title, composited_updates):
        self.url = url
        self.scroll = scroll
        self.height = height
        self.display_list = display_list
        self.title = title
        # None이면 합성을 다시 하고, 딕셔너리면 그리기 목록의 효과만 갱신한다.
        self.composited_updates = composited_updates


class Browser:
    #프로세스 전체. 창 목록과 SDL 이벤트만 가진다.
    def __init__(self):
        threading.current_thread().name = "Browser thread"
        self.windows = []
        self.windows_by_id = {}
        self.measure = MeasureTime()

    def quit_tabs(self, windows):
        self.measure.remember_threads()
        tabs = [tab for window in windows for tab in window.tabs]
        for tab in tabs:
            tab.task_runner.set_needs_quit()
        for tab in tabs:
            tab.task_runner.main_thread.join(timeout=1.0)

    def new_window(self, url: URL):
        window = Window(self)
        self.windows.append(window)
        self.windows_by_id[window.window_id] = window
        window.new_tab(url)
        sdl2.SDL_RaiseWindow(window.sdl_window)
        return window

    def window_for(self, window_id):
        return self.windows_by_id.get(window_id)

    def close_window(self, window):
        self.windows.remove(window)
        self.windows_by_id.pop(window.window_id, None)
        window.destroy()
        self.quit_tabs([window])
        if not self.windows:
            self.measure.finish()
            sdl2.SDL_Quit()
            sys.exit()

    def handle_quit(self):
        self.quit_tabs(list(self.windows))
        self.measure.finish()
        for window in list(self.windows):
            window.destroy()
        self.windows.clear()
        self.windows_by_id.clear()


def add_parent_pointers(nodes, parent=None):
    for node in nodes:
        node.parent = parent
        add_parent_pointers(node.children, node)

class CompositedLayer:
    # 한 번 래스터한 그림을 GPU 텍스처에 남겨, 다음 프레임은 그 텍스처를 붙인다.
    def __init__(self, skia_context, display_item):
        self.skia_context = skia_context
        self.surface = None
        self.display_items = [display_item]

    def can_merge(self, display_item):
        return display_item.parent == self.display_items[0].parent

    def add(self, display_item):
        self.display_items.append(display_item)

    def composited_bounds(self):
        rect = skia.Rect.MakeEmpty()
        for item in self.display_items:
            rect.join(absolute_to_local(
                item, local_to_absolute(item, item.rect)))
        rect.outset(1, 1)
        return rect

    def absolute_bounds(self):
        rect = skia.Rect.MakeEmpty()
        for item in self.display_items:
            rect.join(local_to_absolute(item, item.rect))
        return rect

    def raster(self):
        bounds = self.composited_bounds()
        if bounds.isEmpty():
            return
        irect = bounds.roundOut()
        if not self.surface:
            self.surface = skia.Surface.MakeRenderTarget(
                self.skia_context, skia.Budgeted.kNo,
                skia.ImageInfo.MakeN32Premul(
                    int(irect.width()), int(irect.height())))
            assert self.surface is not None
        canvas = self.surface.getCanvas()
        canvas.clear(skia.ColorTRANSPARENT)
        canvas.save()
        canvas.translate(-bounds.left(), -bounds.top())
        for item in self.display_items:
            item.execute(canvas)
        canvas.restore()
        if SHOW_COMPOSITED_LAYER_BORDERS:
            DrawOutline(
                skia.Rect.MakeXYWH(1, 1, irect.width() - 2, irect.height() - 2),
                "red", 1).execute(canvas)

class Window:
    #창 하나. SDL 창과 크롬, 탭 표면을 가진다.
    def __init__(self, browser: Browser):
        self.browser = browser
        self.tabs = []
        self.active_tab = None
        self.focus = None
        self.width = WIDTH
        self.height = HEIGHT
        # SDL은 이 값을 다음에 만들 창에 적용하므로, 창보다 먼저 둔다.
        sdl2.SDL_GL_SetAttribute(sdl2.SDL_GL_CONTEXT_MAJOR_VERSION, 3)
        sdl2.SDL_GL_SetAttribute(sdl2.SDL_GL_CONTEXT_MINOR_VERSION, 2)
        sdl2.SDL_GL_SetAttribute(
            sdl2.SDL_GL_CONTEXT_FORWARD_COMPATIBLE_FLAG, True)
        sdl2.SDL_GL_SetAttribute(
            sdl2.SDL_GL_CONTEXT_PROFILE_MASK,
            sdl2.SDL_GL_CONTEXT_PROFILE_CORE)
        self.sdl_window = sdl2.SDL_CreateWindow(
            b"Browser",
            sdl2.SDL_WINDOWPOS_CENTERED,
            sdl2.SDL_WINDOWPOS_CENTERED,
            self.width,
            self.height,
            sdl2.SDL_WINDOW_SHOWN | sdl2.SDL_WINDOW_RESIZABLE | sdl2.SDL_WINDOW_OPENGL)
        if not self.sdl_window:
            message = sdl2.SDL_GetError()
            if isinstance(message, bytes):
                message = message.decode()
            raise RuntimeError(message)
        self.window_id = sdl2.SDL_GetWindowID(self.sdl_window)
        shown_w, shown_h = ctypes.c_int(), ctypes.c_int()
        sdl2.SDL_GetWindowSize(
            self.sdl_window, ctypes.byref(shown_w), ctypes.byref(shown_h))
        self.width = shown_w.value
        self.height = shown_h.value
        self.gl_context = sdl2.SDL_GL_CreateContext(self.sdl_window)
        if not self.gl_context:
            message = sdl2.SDL_GetError()
            if isinstance(message, bytes):
                message = message.decode()
            raise RuntimeError(message)
        print(("OpenGL initialized: vendor={}," +
            "renderer={}").format(
            OpenGL.GL.glGetString(OpenGL.GL.GL_VENDOR),
            OpenGL.GL.glGetString(OpenGL.GL.GL_RENDERER)))
        self.skia_context = skia.GrDirectContext.MakeGL()
        self.chrome = Chrome(self)
        self.root_surface = self.make_root_surface()
        self.chrome_surface = self.make_chrome_surface()
        self.tab_surface = None
        self.lock = threading.RLock()
        self.animation_timer = None
        self.needs_composite = False
        self.needs_raster = False
        self.needs_draw = False
        self.composited_updates = {}
        self.composited_layers = []
        self.draw_list = []
        self.needs_animation_frame = True
        self.active_tab_url = None
        self.active_tab_scroll = 0
        self.active_tab_height = 0
        self.active_tab_display_list = None
        self.active_tab_title = ""
    def use_gl(self):
        # OpenGL 상태는 스레드에 하나뿐이다. 이 창의 컨텍스트를 현재 것으로 잡는다.
        sdl2.SDL_GL_MakeCurrent(self.sdl_window, self.gl_context)

    def destroy(self):
        if self.gl_context and self.sdl_window:
            sdl2.SDL_GL_MakeCurrent(self.sdl_window, self.gl_context)
        self.root_surface = None
        self.chrome_surface = None
        self.tab_surface = None
        self.skia_context = None
        if self.gl_context:
            sdl2.SDL_GL_DeleteContext(self.gl_context)
            self.gl_context = None
        if self.sdl_window:
            sdl2.SDL_DestroyWindow(self.sdl_window)
            self.sdl_window = None

    def drawable_size(self):
        draw_w, draw_h = ctypes.c_int(), ctypes.c_int()
        sdl2.SDL_GL_GetDrawableSize(
            self.sdl_window, ctypes.byref(draw_w), ctypes.byref(draw_h))
        return draw_w.value, draw_h.value

    def make_root_surface(self):
        # 프레임버퍼 0은 이 창의 화면이다. 맥에서는 포인트보다 픽셀이 더 많다.
        self.use_gl()
        draw_w, draw_h = self.drawable_size()
        surface = skia.Surface.MakeFromBackendRenderTarget(
            self.skia_context,
            skia.GrBackendRenderTarget(
                draw_w, draw_h, 0, 0,
                skia.GrGLFramebufferInfo(0, OpenGL.GL.GL_RGBA8)),
            skia.kBottomLeft_GrSurfaceOrigin,
            skia.kRGBA_8888_ColorType,
            skia.ColorSpace.MakeSRGB())
        assert surface is not None
        return surface

    def make_chrome_surface(self):
        self.use_gl()
        surface = skia.Surface.MakeRenderTarget(
            self.skia_context, skia.Budgeted.kNo,
            skia.ImageInfo.MakeN32Premul(
                self.width, math.ceil(self.chrome.bottom)))
        assert surface is not None
        return surface

    def make_tab_surface(self, tab_height):
        self.use_gl()
        surface = skia.Surface.MakeRenderTarget(
            self.skia_context, skia.Budgeted.kNo,
            skia.ImageInfo.MakeN32Premul(self.width, math.ceil(tab_height)))
        assert surface is not None
        return surface

    @property
    def tab_height(self):
        return self.height - self.chrome.bottom

    def handle_new_window(self):
        self.browser.new_window(URL(NEW_TAB_URL))

    def new_tab(self, url: URL):
        self.lock.acquire(blocking=True)
        try:
            self.new_tab_internal(url)
        finally:
            self.lock.release()

    def new_tab_internal(self, url: URL):
        new_tab = Tab(self, self.width, self.tab_height)
        self.tabs.append(new_tab)
        self.set_active_tab(new_tab)
        self.schedule_load(url)

    def set_active_tab(self, tab):
        # 다른 탭으로 바꾸면 브라우저 스레드는 그 탭의 스크롤을 아직 모른다.
        # 0은 자리표시이고, 탭이 자기 스크롤을 커밋하게 표시해 둔다.
        if tab != self.active_tab:
            tab.scroll_changed_in_tab = True
        self.active_tab = tab
        self.composited_layers = []
        self.draw_list = []
        self.composited_updates = {}
        self.active_tab_scroll = 0
        self.active_tab_url = None
        self.active_tab_height = 0
        self.active_tab_display_list = None
        self.active_tab_title = ""
        self.needs_animation_frame = True
        self.animation_timer = None

    def schedule_go_back(self):
        tab = self.active_tab
        if tab is not None:
            tab.task_runner.schedule_task(Task(tab.go_back))

    def schedule_render(self, tab):
        tab.task_runner.schedule_task(Task(tab.set_needs_render))

    def schedule_load(self, url, payload=None):
        tab = self.active_tab
        if tab is None:
            return
        tab.task_runner.clear_pending_tasks()
        tab.task_runner.schedule_task(Task(tab.load, url, payload))

    def clamp_scroll(self, scroll):
        # 문서 높이에서 지금 보이는 탭 영역 높이를 뺀 값이 최대 스크롤이다.
        height = self.active_tab_height
        maxscroll = height - self.tab_height
        return max(0, min(scroll, maxscroll))

    def _scroll_by(self, step):
        if not self.active_tab_height:
            return False
        self.active_tab_scroll = self.clamp_scroll(
            self.active_tab_scroll + step)
        self.set_needs_draw()
        self.needs_animation_frame = True
        return True

    def handle_down(self):
        # 스크롤은 메인 스레드를 기다리지 않는다. 느린 스크립트 중에도 화면이 움직인다.
        self.lock.acquire(blocking=True)
        self._scroll_by(SCROLL_STEP)
        self.lock.release()

    def handle_up(self):
        self.lock.acquire(blocking=True)
        self._scroll_by(-SCROLL_STEP)
        self.lock.release()

    def handle_mouse_wheel(self, event):
        self.lock.acquire(blocking=True)
        delta = event.y
        if delta == 0 and hasattr(event, "preciseY"):
            delta = event.preciseY
        if delta > 0:
            self._scroll_by(-SCROLL_STEP)
        elif delta < 0:
            self._scroll_by(SCROLL_STEP)
        self.lock.release()

    def handle_click(self, e):
        self.lock.acquire(blocking=True)
        if self.active_tab is None:
            self.lock.release()
            return
        if e.y < self.chrome.bottom:
            self.focus = None
            self.chrome.click(e.x, e.y)
            self.set_needs_raster()
        else:
            if self.focus != "content":
                self.focus = "content"
                self.chrome.blur()
                self.set_needs_raster()
            tab_y = e.y - self.chrome.bottom
            task = Task(self.active_tab.click, e.x, tab_y)
            self.active_tab.task_runner.schedule_task(task)
        self.lock.release()

    def handle_key(self, char):
        if len(char) == 0: return
        if not (0x20 <= ord(char) < 0x7f): return
        self.lock.acquire(blocking=True)
        if self.chrome.keypress(char):
            self.set_needs_raster()
        elif self.focus == "content" and self.active_tab is not None:
            task = Task(self.active_tab.keypress, char)
            self.active_tab.task_runner.schedule_task(task)
        self.lock.release()

    def handle_enter(self):
        self.lock.acquire(blocking=True)
        if self.chrome.enter():
            self.set_needs_raster()
        self.lock.release()

    def handle_backspace(self):
        self.lock.acquire(blocking=True)
        if self.chrome.focus == "address bar":
            self.chrome.delete()
            self.set_needs_raster()
        self.lock.release()

    def handle_resize(self, width, height):
        self.lock.acquire(blocking=True)
        width = int(width)
        height = int(height)
        if width <= 1 or height <= self.chrome.bottom:
            self.lock.release()
            return
        if width == self.width and height == self.height:
            self.lock.release()
            return
        self.width = width
        self.height = height
        self.root_surface = self.make_root_surface()
        self.chrome_surface = self.make_chrome_surface()
        for tab in self.tabs:
            tab.task_runner.schedule_task(
                Task(tab.resize, self.width, self.tab_height))
        self.set_needs_raster()
        self.lock.release()

    def set_needs_raster(self):
        self.needs_raster = True
        self.needs_draw = True

    def set_needs_composite(self):
        self.needs_composite = True
        self.needs_raster = True
        self.needs_draw = True

    def set_needs_draw(self):
        self.needs_draw = True

    def set_needs_animation_frame(self, tab):
        self.lock.acquire(blocking=True)
        if tab == self.active_tab:
            self.needs_animation_frame = True
        self.lock.release()

    def commit(self, tab, data):
        # 메인 스레드가 레이아웃 결과를 넘긴다. 보이는 탭의 결과만 화면에 쓴다.
        self.lock.acquire(blocking=True)
        if tab == self.active_tab:
            self.active_tab_url = data.url
            if data.scroll is not None:
                self.active_tab_scroll = data.scroll
            self.active_tab_height = data.height
            self.active_tab_title = data.title
            if data.display_list:
                self.active_tab_display_list = data.display_list
            self.animation_timer = None
            self.composited_updates = data.composited_updates
            if self.composited_updates is None:
                self.composited_updates = {}
                self.set_needs_composite()
            else:
                self.set_needs_draw()
        self.lock.release()

    def composite_raster_and_draw(self):
        self.lock.acquire(blocking=True)
        if not self.needs_composite and \
                not self.needs_raster and \
                not self.needs_draw:
            self.lock.release()
            return
        self.use_gl()
        self.browser.measure.time('composite_raster_and_draw')
        try:
            if self.needs_composite:
                self.composite()
            if self.needs_raster:
                self.raster_chrome()
                self.raster_tab()
            if self.needs_draw:
                self.paint_draw_list()
                self.draw()
            self.needs_composite = False
            self.needs_raster = False
            self.needs_draw = False
        finally:
            self.browser.measure.stop('composite_raster_and_draw')
            self.lock.release()

    def schedule_animation_frame(self):
        # 래스터가 끝나 타이머가 비기 전에는 다음 프레임을 넣지 않는다.
        def callback():
            self.lock.acquire(blocking=True)
            active_tab = self.active_tab
            scroll = self.active_tab_scroll
            self.needs_animation_frame = False
            self.lock.release()
            if active_tab:
                task = Task(active_tab.run_animation_frame, scroll)
                active_tab.task_runner.schedule_task(task)
        self.lock.acquire(blocking=True)
        if self.needs_animation_frame and not self.animation_timer:
            self.animation_timer = threading.Timer(REFRESH_RATE_SEC, callback)
            self.animation_timer.start()
        self.lock.release()

    def raster_tab(self):
        for composited_layer in self.composited_layers:
            composited_layer.raster()

    def raster_chrome(self):
        canvas = self.chrome_surface.getCanvas()
        canvas.clear(skia.ColorWHITE)
        for cmd in self.chrome.paint():
            cmd.execute(canvas)

    def draw(self):
        self.lock.acquire(blocking=True)
        try:
            self._draw_locked()
        finally:
            self.lock.release()

    def _draw_locked(self):
        self.use_gl()
        if self.active_tab_title:
            sdl2.SDL_SetWindowTitle(
                self.sdl_window, self.active_tab_title.encode("utf8"))
        canvas = self.root_surface.getCanvas()
        canvas.clear(skia.ColorWHITE)
        draw_w, draw_h = self.drawable_size()
        canvas.save()
        canvas.scale(draw_w / self.width, draw_h / self.height)
        canvas.save()
        canvas.translate(0, self.chrome.bottom - self.active_tab_scroll)
        for item in self.draw_list:
            item.execute(canvas)
        canvas.restore()
        self.paint_scrollbar(canvas, self.chrome.bottom)
        chrome_rect = skia.Rect.MakeLTRB(0, 0, self.width, self.chrome.bottom)
        canvas.save()
        canvas.clipRect(chrome_rect)
        self.chrome_surface.draw(canvas, 0, 0)
        canvas.restore()
        canvas.restore()
        # GPU에 쌓인 명령을 실행하고, 더블 버퍼의 뒷면을 화면으로 올린다.
        self.root_surface.flushAndSubmit()
        sdl2.SDL_GL_SwapWindow(self.sdl_window)

    def composite(self):
        # 디스플레이 리스트를 다시 래스터할 레이어와, 매 프레임 그릴 효과로 나눈다.
        self.composited_layers = []
        if not self.active_tab_display_list:
            return
        add_parent_pointers(self.active_tab_display_list)
        all_commands = []
        for cmd in self.active_tab_display_list:
            all_commands = tree_to_list(cmd, all_commands)
        non_composited_commands = [cmd
            for cmd in all_commands
            if isinstance(cmd, PaintCommand) or not cmd.needs_compositing
            if not cmd.parent or cmd.parent.needs_compositing
        ]
        for cmd in non_composited_commands:
            did_break = False
            for layer in reversed(self.composited_layers):
                if layer.can_merge(cmd):
                    layer.add(cmd)
                    did_break = True
                    break
                elif skia.Rect.Intersects(
                        layer.absolute_bounds(),
                        local_to_absolute(cmd, cmd.rect)):
                    self.composited_layers.append(
                        CompositedLayer(self.skia_context, cmd))
                    did_break = True
                    break
            if not did_break:
                self.composited_layers.append(
                    CompositedLayer(self.skia_context, cmd))
        for layer in self.composited_layers:
            bottom = layer.absolute_bounds().bottom()
            if bottom > self.active_tab_height:
                self.active_tab_height = bottom

    def get_latest(self, effect):
        node = effect.node
        if node not in self.composited_updates:
            return effect
        if not isinstance(effect, Blend):
            return effect
        return self.composited_updates[node]

    def paint_draw_list(self):
        new_effects = {}
        self.draw_list = []
        for composited_layer in self.composited_layers:
            current_effect = DrawCompositedLayer(composited_layer)
            if not composited_layer.display_items:
                continue
            parent = composited_layer.display_items[0].parent
            while parent:
                new_parent = self.get_latest(parent)
                if new_parent in new_effects:
                    new_effects[new_parent].children.append(current_effect)
                    break
                else:
                    current_effect = new_parent.clone(current_effect)
                    new_effects[new_parent] = current_effect
                    parent = parent.parent
            if not parent:
                self.draw_list.append(current_effect)

    def paint_scrollbar(self, canvas, offset):
        if not self.active_tab_display_list:
            return
        max_scroll = max(0, self.active_tab_height - self.tab_height)
        if max_scroll == 0:
            return
        scrollbar_height = self.tab_height * self.tab_height / self.active_tab_height
        scrollbar_height = max(SCROLLBAR_MIN_HEIGHT, min(scrollbar_height, self.tab_height))
        pos_x1 = self.width - SCROLLBAR_WIDTH
        pos_y1 = offset + (self.active_tab_scroll / max_scroll) * (self.tab_height - scrollbar_height)
        pos_x2 = self.width
        pos_y2 = pos_y1 + scrollbar_height
        DrawRect(skia.Rect.MakeLTRB(pos_x1, pos_y1, pos_x2, pos_y2), "blue").execute(canvas)


class Tab:
    def __init__(self, window, width: int, tab_height: int):
        self.window = window
        self.width = width
        self.tab_height = tab_height
        self.nodes = None
        self.document = None
        self.scroll = 0
        self.scroll_changed_in_tab = False
        self.display_list = []
        self.url = None
        self.history = []
        self.title = ""
        self.focus = None
        self.js = None
        self.needs_style = False
        self.needs_layout = False
        self.needs_paint = False
        self.composited_updates = []
        self.zoom = 1
        self.task_runner = TaskRunner(self)
        self.task_runner.start_thread()

    @property
    def doc_height(self):
        if self.document is None:
            return 0
        return self.document.height.get() + 2 * VSTEP

    @property
    def max_scroll(self):
        return max(0, self.doc_height - self.tab_height)

    def clamp_scroll(self, scroll):
        height = math.ceil(self.document.height.get() + 2 * VSTEP)
        maxscroll = height - self.tab_height
        return max(0, min(scroll, maxscroll))

    def resize(self, width: int, tab_height: int):
        self.width = width
        self.tab_height = tab_height
        if self.nodes is None:
            return
        self.set_needs_render()
        self.render()
        self.scroll = min(self.scroll, self.max_scroll)

    def set_needs_render(self):
        self.needs_style = True
        self.window.set_needs_animation_frame(self)

    def set_needs_layout(self):
        self.needs_layout = True
        self.window.set_needs_animation_frame(self)

    def set_needs_paint(self):
        self.needs_paint = True
        self.window.set_needs_animation_frame(self)

    def click(self, x, y):
        self.render()
        blurred = self.focus
        if self.focus:
            self.focus.is_focused = False
            self.focus = None
        try:
            y += self.scroll
            loc_rect = skia.Rect.MakeXYWH(x, y, 1, 1)
            objs = [obj for obj in tree_to_list(self.document, [])
                if not obj.x.dirty and absolute_bounds_for_obj(obj).intersects(loc_rect)]
            if not objs:
                return
            elt = objs[-1].node
            while elt:
                if isinstance(elt, Text):
                    pass
                elif elt.tag == "a" and "href" in elt.attributes:
                    if self.js.dispatch_event("click", elt): return
                    url = self.url.resolve(elt.attributes["href"])
                    return self.load(url)
                elif elt.tag == "input" :
                    if self.js.dispatch_event("click", elt): return
                    self.focus = elt
                    elt.is_focused = True
                    elt.attributes["value"] = ""
                    self.set_needs_render()
                    return
                elif "contenteditable" in elt.attributes:
                    if self.js.dispatch_event("click", elt): return
                    self.focus = elt
                    elt.is_focused = True
                    self.set_needs_render()
                    return
                elif elt.tag == "button":
                    if self.js.dispatch_event("click", elt): return
                    while elt:
                        if elt.tag == "form" and "action" in elt.attributes:
                            return self.submit_form(elt)
                        elt = elt.parent
                elt = elt.parent
        finally:
            if blurred and self.focus is None:
                self.set_needs_render()

    def go_back(self):
        if len(self.history) > 1:
            self.history.pop()
            back = self.history.pop()
            self.load(back)

    def load(self, url: URL, payload=None):
        self.scroll = 0
        self.scroll_changed_in_tab = True
        self.task_runner.clear_pending_tasks()
        headers, body = url.request(self.url, payload)
        self.url = url
        self.history.append(url)
        self.allowed_origins = None
        if "content-security-policy" in headers:
            csp = headers["content-security-policy"].split()
            if len(csp) > 0 and csp[0] == "default-src":
                self.allowed_origins = []
                for origin in csp[1:]:
                    self.allowed_origins.append(URL(origin).origin())
        self.nodes = HTMLParser(body).parse()
        self.rules = DEFAULT_STYLE_SHEET.copy()
        if self.js:
            self.js.discarded = True
        self.js = JSContext(self)
        node_list = tree_to_list(self.nodes, [])
        #<title> 태그의 텍스트를 받아온다.
        title_tag = [node for node in node_list if isinstance(node, Element) and node.tag == "title"]
        if title_tag:
            self.title = "".join(child.text for child in title_tag[0].children if isinstance(child, Text))
        else:
            self.title = str(self.url)
        #<script> 태그의 스크립트를 받아온다.
        scripts = [node.attributes["src"] for node in node_list
                if isinstance(node, Element) and node.tag == "script"
                and "src" in node.attributes]
        for script in scripts:
            script_url = url.resolve(script)
            if not self.allowed_request(script_url):
                print("Blocked script", script, "due to CSP")
                continue
            try:
                header, body = script_url.request(url)
            except:
                continue
            task = Task(self.js.run, script_url, body)
            self.task_runner.schedule_task(task)
        #<link> 태그의 스타일시트를 받아온다.
        links = [node.attributes["href"] for node in node_list
                if isinstance(node, Element) and node.tag == "link"
                and node.attributes.get("rel") == "stylesheet"
                and "href" in node.attributes]
        for link in links:
            style_url = url.resolve(link)
            if not self.allowed_request(style_url):
                print("Blocked style", link, "due to CSP")
                continue
            try:
                header, body = style_url.request(url)
            except Exception:
                continue
            self.rules.extend(CSSParser(body).parse())
        style_nodes = [node for node in node_list #<style> 태그의 스타일을 미리 RULE에 넣는다.
            if isinstance(node, Element) and node.tag == "style"
        ]
        for style_node in style_nodes:
            css = "".join( child.text for child in style_node.children if isinstance(child, Text))
            self.rules.extend(CSSParser(css).parse())
        self.document = DocumentLayout(self.nodes, self.width)
        self.set_needs_render()

    def allowed_request(self, url):
        return self.allowed_origins == None or \
            url.origin() in self.allowed_origins

    def run_animation_frame(self, scroll):
        # 브라우저 스레드의 스크롤을 받되, 이 탭이 이미 스크롤을 바꿨으면 유지한다.
        if not self.scroll_changed_in_tab:
            self.scroll = scroll
        if self.js:
            self.js.evaluate("evaljs", "__runRAFHandlers()")
        if self.nodes:
            for node in tree_to_list(self.nodes, []):
                for (property_name, animation) in node.animations.items():
                    value = animation.animate()
                    if value:
                        node.style.get()[property_name] = value
                        self.composited_updates.append(node)
                        self.set_needs_paint()
        needs_composite = self.needs_style or self.needs_layout
        self.render()
        if self.document is None:
            return
        document_height = math.ceil(self.document.height.get() + 2 * VSTEP)
        commit_scroll = None
        if self.scroll_changed_in_tab:
            commit_scroll = self.scroll
        composited_updates = None
        if not needs_composite:
            composited_updates = {}
            for node in self.composited_updates:
                composited_updates[node] = node.blend_op
        self.composited_updates = []
        commit_data = CommitData(
            self.url, commit_scroll, document_height, self.display_list,
            self.title, composited_updates)
        self.display_list = None
        self.window.commit(self, commit_data)
        self.scroll_changed_in_tab = False

    def render(self):
        if not (self.needs_style or self.needs_layout or self.needs_paint):
            return
        self.window.browser.measure.time('render')
        try:
            if self.needs_style:
                style(self.nodes, sorted(self.rules, key=cascade_priority), self)
                self.needs_layout = True
                self.needs_style = False
            if self.needs_layout:
                if self.document is None:
                    self.document = DocumentLayout(self.nodes, self.width)
                self.document.layout(self.width, self.zoom)
                self.needs_paint = True
                self.needs_layout = False
            if self.needs_paint:
                self.display_list = []
                paint_tree(self.document, self.display_list)
                for item in self.display_list:
                    print_tree(item)
                self.needs_paint = False
            if self.document is not None:
                clamped_scroll = self.clamp_scroll(self.scroll)
                if clamped_scroll != self.scroll:
                    self.scroll_changed_in_tab = True
                self.scroll = clamped_scroll
        finally:
            self.window.browser.measure.stop('render')

    def raster(self, canvas):
        for cmd in self.display_list:
            cmd.execute(canvas)

    def paint_scrollbar(self, canvas, offset):
        if not self.display_list or self.max_scroll == 0:
            return
        scrollbar_height = self.tab_height * self.tab_height / self.doc_height
        scrollbar_height = max(SCROLLBAR_MIN_HEIGHT, min(scrollbar_height, self.tab_height))
        pos_x1 = self.width - SCROLLBAR_WIDTH
        pos_y1 = offset + (self.scroll / self.max_scroll) * (self.tab_height - scrollbar_height)
        pos_x2 = self.width
        pos_y2 = pos_y1 + scrollbar_height
        DrawRect(skia.Rect.MakeLTRB(pos_x1, pos_y1, pos_x2, pos_y2), "blue").execute(canvas)

    def keypress(self, char):
        if not self.focus:
            return
        if self.js.dispatch_event("keydown", self.focus): return
        if "contenteditable" in self.focus.attributes:
            text_nodes = [
                t for t in tree_to_list(self.focus, [])
                if isinstance(t, Text)
            ]
            if text_nodes:
                last_text = text_nodes[-1]
            else:
                last_text = Text("", self.focus)
                self.focus.children.append(last_text)
            last_text.text += char
            mark_children_dirty(self.focus)
            self.set_needs_render()
            return
        self.focus.attributes["value"] += char
        self.set_needs_render()

    def submit_form(self, elt):
        if self.js.dispatch_event("submit", elt): return
        inputs = [node for node in tree_to_list(elt, []) if isinstance(node, Element) and node.tag == "input" and "name" in node.attributes]
        body = ""
        for input in inputs:
            name = input.attributes["name"]
            value = input.attributes.get("value", "")
            name = urllib.parse.quote(name)
            value = urllib.parse.quote(value)
            body += "&" + name + "=" + value
        body = body[1:]
        url = self.url.resolve(elt.attributes["action"])
        method = elt.attributes.get("method", "get").casefold()
        if method == "post":
            self.load(url, body)
        else:
            separator = "&" if "?" in url.path else "?"
            url.path += separator + body
            self.load(url)


def mainloop(browser):
    event = sdl2.SDL_Event()
    while True:
        while sdl2.SDL_PollEvent(ctypes.byref(event)) != 0:
            if event.type == sdl2.SDL_QUIT:
                browser.handle_quit()
                sdl2.SDL_Quit()
                sys.exit()
            elif event.type == sdl2.SDL_WINDOWEVENT:
                window = browser.window_for(event.window.windowID)
                if window is None:
                    continue
                if event.window.event == sdl2.SDL_WINDOWEVENT_CLOSE:
                    browser.close_window(window)
                elif event.window.event == sdl2.SDL_WINDOWEVENT_SIZE_CHANGED:
                    window.handle_resize(event.window.data1, event.window.data2)
                elif event.window.event == sdl2.SDL_WINDOWEVENT_EXPOSED:
                    window.draw()
            elif event.type == sdl2.SDL_MOUSEBUTTONUP:
                window = browser.window_for(event.button.windowID)
                if window:
                    window.handle_click(event.button)
            elif event.type == sdl2.SDL_MOUSEWHEEL:
                window = browser.window_for(event.wheel.windowID)
                if window:
                    window.handle_mouse_wheel(event.wheel)
            elif event.type == sdl2.SDL_KEYDOWN:
                window = browser.window_for(event.key.windowID)
                if window is None:
                    continue
                sym = event.key.keysym.sym
                mod = event.key.keysym.mod
                if sym == sdl2.SDLK_RETURN:
                    window.handle_enter()
                elif sym == sdl2.SDLK_DOWN:
                    window.handle_down()
                elif sym == sdl2.SDLK_UP:
                    window.handle_up()
                elif sym == sdl2.SDLK_BACKSPACE:
                    window.handle_backspace()
                elif sym == sdl2.SDLK_n and (mod & sdl2.KMOD_CTRL):
                    window.handle_new_window()
            elif event.type == sdl2.SDL_TEXTINPUT:
                window = browser.window_for(event.text.windowID)
                if window is None:
                    continue
                text = event.text.text
                if isinstance(text, bytes):
                    text = text.decode("utf8")
                window.handle_key(text.replace("\x00", ""))
        # 탭 일은 각 탭의 메인 스레드가 한다. 이 스레드는 픽셀을 창에 옮긴다.
        for window in list(browser.windows):
            window.composite_raster_and_draw()
            window.schedule_animation_frame()

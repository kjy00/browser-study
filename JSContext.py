from blockLayout import HTMLParser, mark_children_dirty
from cssParser import CSSParser, tree_to_list
import dukpy
import threading

EVENT_DISPATCH_JS = "new Node(dukpy.handle).dispatchEvent(new Event(dukpy.type))"
SETTIMEOUT_JS = "__runSetTimeout(dukpy.handle)"
XHR_ONLOAD_JS = "__runXHROnload(dukpy.out, dukpy.handle)"
RUNTIME_JS = open("runtime.js").read()
class JSContext:
    def __init__(self, tab):
        self.tab = tab
        self.discarded = False
        self.node_to_handle = {}
        self.handle_to_node = {}
        self.interp = dukpy.JSInterpreter()
        self.interp.export_function("log", print)
        self.interp.export_function("querySelectorAll", self.querySelectorAll)
        self.interp.export_function("getAttribute", self.getAttribute)
        self.interp.export_function("innerHTML_set", self.innerHTML_set)
        self.interp.export_function("style_set", self.style_set)
        self.interp.export_function("XMLHttpRequest_send", self.XMLHttpRequest_send)
        self.interp.export_function("setTimeout", self.setTimeout)
        self.interp.export_function("requestAnimationFrame", self.requestAnimationFrame)
        self.evaluate("evaljs", RUNTIME_JS)
    def evaluate(self, name, code, **kwargs):
        self.tab.window.browser.measure.time(name)
        try:
            return self.interp.evaljs(code, **kwargs)
        finally:
            self.tab.window.browser.measure.stop(name)
    def run(self, script, code):
        try:
            return self.evaluate("evaljs", code)
        except dukpy.JSRuntimeError as e:
            print("Script", script, "crashed", e)
    def querySelectorAll(self, selector_text):
        selector = CSSParser(selector_text).selector()
        nodes = [node for node in tree_to_list(self.tab.nodes, []) if selector.matches(node)]
        return [self.get_handle(node) for node in nodes]
    def get_handle(self, elt):
        if elt not in self.node_to_handle:
            handle = len(self.node_to_handle)
            self.node_to_handle[elt] = handle
            self.handle_to_node[handle] = elt
        else:
            handle = self.node_to_handle[elt]
        return handle
    def getAttribute(self, handle, attr):
        elt = self.handle_to_node[handle]
        attr = elt.attributes.get(attr, None)
        return attr if attr else ""
    def dispatch_event(self, type, elt):
        handle = self.node_to_handle.get(elt, -1)
        do_default = self.evaluate(
            "evaljs", EVENT_DISPATCH_JS, type=type, handle=handle)
        return not do_default
    def innerHTML_set(self, handle, s):
        doc = HTMLParser("<html><body>" + s + "</body></html>").parse()
        new_nodes = doc.children[0].children
        elt = self.handle_to_node[handle]
        elt.children = new_nodes
        for child in elt.children:
            child.parent = elt
        mark_children_dirty(elt)
        self.tab.set_needs_render()
    def style_set(self, handle, s):
        # 다음 프레임의 render가 style 속성을 다시 읽어 투명도 같은 값을 반영한다.
        elt = self.handle_to_node[handle]
        elt.attributes["style"] = s
        elt.style.mark()
        self.tab.set_needs_render()
    def dispatch_settimeout(self, handle):
        if self.discarded: return
        self.evaluate("evaljs", SETTIMEOUT_JS, handle=handle)
    def requestAnimationFrame(self):
        self.tab.window.set_needs_animation_frame(self.tab)
    def setTimeout(self, handle, time):
        # 타이머 스레드는 자바스크립트를 직접 실행하지 않고, 태스크만 넣는다.
        from browser import Task
        def run_callback():
            task = Task(self.dispatch_settimeout, handle)
            self.tab.task_runner.schedule_task(task)
        threading.Timer(time / 1000.0, run_callback).start()
    def dispatch_xhr_onload(self, out, handle):
        if self.discarded: return
        self.evaluate("evaljs", XHR_ONLOAD_JS, out=out, handle=handle)
    def XMLHttpRequest_send(self, method, url, body, isasync, handle):
        full_url = self.tab.url.resolve(url)
        if not self.tab.allowed_request(full_url):
            raise Exception("Cross-origin XHR blocked by CSP")
        if full_url.origin() != self.tab.url.origin():
            raise Exception("Cross-origin XHR request not allowed")
        from browser import Task
        def run_load():
            headers, response = full_url.request(self.tab.url, body)
            task = Task(self.dispatch_xhr_onload, response, handle)
            self.tab.task_runner.schedule_task(task)
            return response
        if not isasync:
            return run_load()
        else:
            threading.Thread(target=run_load).start()

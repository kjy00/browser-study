class ProtectedField:
    # 필드 값과, 그 값이 아직 못 쓰는지 표시를 같이 둔다.
    # invalidations는 이 값을 읽어서 계산되는 다른 필드들이다.
    def __init__(self):
        self.value = None
        self.dirty = True
        self.invalidations = set()

    def mark(self):
        if self.dirty: return
        self.dirty = True

    def get(self):
        assert not self.dirty
        return self.value

    def set(self, value):
        # 값이 그대로면 이 값을 읽던 필드들은 다시 계산할 필요가 없다.
        if value != self.value:
            self.notify()
        self.value = value
        self.dirty = False

    def notify(self):
        for field in self.invalidations:
            field.mark()

    def read(self, notify):
        self.invalidations.add(notify)
        return self.get()

    def copy(self, field):
        self.set(field.read(notify=self))

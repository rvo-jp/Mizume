"""Use the official SQLite build for independent live readers and SQL controls."""

from contextlib import contextmanager
import ctypes as c


Row = c.CFUNCTYPE(c.c_int, c.c_void_p, c.c_int, c.POINTER(c.c_char_p), c.POINTER(c.c_char_p))


class SqlError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


class Connection:
    def __init__(self, api, handle):
        self.api = api
        self.handle = handle

    def query(self, sql):
        rows = []

        @Row
        def observe(_, fields, values, __):
            rows.append(tuple(values[index].decode() if values[index] is not None else None
                              for index in range(fields)))
            return 0

        code = self.api.sqlite3_exec(self.handle, sql.encode(), observe, None, None)
        if code != 0:
            raise SqlError(code, self.api.sqlite3_errmsg(self.handle).decode())
        return rows


class Library:
    def __init__(self, path):
        self.api = c.CDLL(str(path))
        self.api.sqlite3_libversion.argtypes = ()
        self.api.sqlite3_libversion.restype = c.c_char_p
        assert self.api.sqlite3_libversion() == b"3.54.1"
        self.api.sqlite3_open_v2.argtypes = (
            c.c_char_p, c.POINTER(c.c_void_p), c.c_int, c.c_char_p,
        )
        self.api.sqlite3_open_v2.restype = c.c_int
        self.api.sqlite3_close.argtypes = (c.c_void_p,)
        self.api.sqlite3_close.restype = c.c_int
        self.api.sqlite3_errmsg.argtypes = (c.c_void_p,)
        self.api.sqlite3_errmsg.restype = c.c_char_p
        self.api.sqlite3_exec.argtypes = (c.c_void_p, c.c_char_p, Row, c.c_void_p, c.c_void_p)
        self.api.sqlite3_exec.restype = c.c_int

    @contextmanager
    def connect(self, path, *, create=False, readonly=False):
        pointer = c.c_void_p()
        flags = 1 if readonly else 2
        if create:
            flags |= 4
        code = self.api.sqlite3_open_v2(str(path).encode(), c.byref(pointer), flags, None)
        try:
            if code:
                raise SqlError(code, self.api.sqlite3_errmsg(pointer).decode())
            yield Connection(self.api, pointer)
        finally:
            assert self.api.sqlite3_close(pointer) == 0

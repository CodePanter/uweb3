"""Request-local cookie connection with optional deferred response headers."""

_MISSING = object()


class Connection:
    def __init__(self, request, cookies, cookie_salt, autocommit=True, **kwargs):
        self.autocommit_mode = autocommit
        self.request_object = request
        self.cookies = cookies
        self.cookie_salt = cookie_salt
        self.debug = kwargs.get("debug", False)
        self.uncommitted_cookies = []
        self._original = {}

    def __iter__(self):
        return iter((self.request_object, self.cookies, self.cookie_salt))

    def __getitem__(self, index):
        return (self.request_object, self.cookies, self.cookie_salt)[index]

    def _Apply(self, key, value):
        if value is _MISSING:
            self.cookies.pop(key, None)
        else:
            self.cookies[key] = value

    def _Publish(self, key, value, attrs):
        if value is _MISSING:
            if attrs:
                self.request_object.AddCookie(key, "", **attrs)
            else:
                self.request_object.DeleteCookie(key)
        else:
            self.request_object.AddCookie(key, value, **attrs)

    def _Write(self, key, value, attrs):
        if self.autocommit_mode:
            self._Publish(key, value, attrs)
        else:
            self._original.setdefault(key, self.cookies.get(key, _MISSING))
            self.uncommitted_cookies.append((key, value, attrs))
        self._Apply(key, value)

    def insert(self, key, value, **kwds):
        self._Write(key, value, kwds)

    def update(self, key, value, **kwds):
        self.insert(key, value, **kwds)

    def delete(self, name, **kwds):
        self._Write(name, _MISSING, kwds)

    def rollback(self):
        for key, value in self._original.items():
            self._Apply(key, value)
        self._original.clear()
        self.uncommitted_cookies.clear()

    def autocommit(self, value):
        if value and not self.autocommit_mode:
            self.commit()
        self.autocommit_mode = bool(value)

    def commit(self):
        # Publish in order. If a header fails, only the remaining operations
        # are pending; rollback restores the last successfully published state.
        while self.uncommitted_cookies:
            key, value, attrs = self.uncommitted_cookies[0]
            self._Publish(key, value, attrs)
            self._original[key] = value
            del self.uncommitted_cookies[0]
        self._original.clear()

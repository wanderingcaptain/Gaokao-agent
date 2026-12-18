"""Account-specific DeepSeek access. No plaintext credentials in application storage."""
import base64
import os
import secrets

from database.models import PersonalModel
from providers.client import ModelSettings

PERSISTENT = os.name == 'nt'
_temporary = {}


def _dpapi(data, protect):
    import ctypes as c
    from ctypes import wintypes as w

    class Blob(c.Structure):
        _fields_ = [('size', w.DWORD), ('data', c.c_void_p)]

    buf = c.create_string_buffer(data)
    source = Blob(len(data), c.addressof(buf))
    result = Blob()
    dll = c.WinDLL('crypt32', use_last_error=True)
    fn = dll.CryptProtectData if protect else dll.CryptUnprotectData
    fn.argtypes = [c.POINTER(Blob), c.c_void_p, c.c_void_p, c.c_void_p, c.c_void_p, w.DWORD, c.POINTER(Blob)]
    fn.restype = w.BOOL
    if not fn(c.byref(source), None, None, None, None, 1, c.byref(result)):
        raise c.WinError(c.get_last_error())
    try:
        return c.string_at(result.data, result.size)
    finally:
        c.windll.kernel32.LocalFree(c.c_void_p(result.data))


def personal_settings(db, uid):
    row = db.get(PersonalModel, uid)
    if not row:
        return None
    if row.protected_key.startswith('win:'):
        if not PERSISTENT:
            return None
        try:
            key = _dpapi(base64.b64decode(row.protected_key[4:]), False).decode('ascii')
        except (OSError, ValueError):
            return None
    else:
        key = _temporary.get(row.protected_key)
    if not key:
        return None
    # Personal keys must never go to a gateway set by the server environment.
    return ModelSettings('deepseek', row.model, 'https://api.deepseek.com', key)


def save_personal(db, uid, model=None, key=None):
    row = db.get(PersonalModel, uid)
    old = row.protected_key if row else None
    protected = None
    if model:
        if PERSISTENT:
            protected = 'win:' + base64.b64encode(_dpapi(key.encode('ascii'), True)).decode('ascii')
        else:
            protected = 'session:' + secrets.token_hex(24)
            _temporary[protected] = key
        db.merge(PersonalModel(user_id=uid, model=model, protected_key=protected))
    elif row:
        db.delete(row)
    try:
        db.commit()
    except Exception:
        _temporary.pop(protected, None)
        raise
    _temporary.pop(old, None)

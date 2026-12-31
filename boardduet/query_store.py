"""Remember a read-only GitHub grant only with the corresponding local browser."""
import base64
import ctypes
import json
import os
import secrets

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def _windows(data, encrypt):
    """DPAPI with current-user scope and no UI, including on headless launches."""
    class Blob(ctypes.Structure):
        _fields_=[("length",ctypes.c_uint32),("data",ctypes.c_void_p)]

    source=ctypes.create_string_buffer(data)
    value=Blob(len(data),ctypes.addressof(source))
    output=Blob()
    library=ctypes.WinDLL("crypt32",use_last_error=True)
    call=library.CryptProtectData if encrypt else library.CryptUnprotectData
    call.restype=ctypes.c_int
    call.argtypes=[ctypes.POINTER(Blob),ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,
                   ctypes.c_void_p,ctypes.c_uint32,ctypes.POINTER(Blob)]
    if not call(ctypes.byref(value),None,None,None,None,1,ctypes.byref(output)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(output.data,output.length)
    finally:
        free=ctypes.WinDLL("kernel32").LocalFree
        free.argtypes=[ctypes.c_void_p]
        free.restype=ctypes.c_void_p
        free(output.data)


def _binding(cookie, device, owner, client, end):
    # The random HttpOnly verifier isn't in the workstation state directory.
    # The device digest already binds the origin, selector and the owner's seed.
    context=json.dumps(["BoardDuet/GitHubQuery/v1",device,owner,client,end],separators=(",",":")).encode()
    key=HKDF(algorithm=hashes.SHA256(),length=32,salt=bytes.fromhex(device),
             info=b"BoardDuet/GitHubQuery/v1").derive(cookie.encode("ascii"))
    return AESGCM(key),context


def seal(payload,*binding):
    try:
        cipher,context=_binding(*binding)
        nonce=secrets.token_bytes(12)
        data=nonce+cipher.encrypt(nonce,json.dumps(payload).encode(),context)
        if os.name=="nt":
            data=_windows(data,True)
        return base64.b64encode(data).decode("ascii")
    except (OSError,ValueError,UnsupportedAlgorithm):
        # Login must still work; never downgrade to a plaintext token.
        return None


def open_grant(record,*binding):
    try:
        if not isinstance(record,str) or len(record)>16384:
            return None
        data=base64.b64decode(record,validate=True)
        if os.name=="nt":
            data=_windows(data,False)
        cipher,context=_binding(*binding)
        return json.loads(cipher.decrypt(data[:12],data[12:],context))
    except (OSError,ValueError,InvalidTag,UnsupportedAlgorithm):
        return None

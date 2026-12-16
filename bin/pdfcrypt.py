# -*- coding: utf-8 -*-
"""PDF 암호 부품 (PDFCRYPT_VER 1.0.0, 0.9.185 — PDF 편집 2.0 '암호 걸기·풀기')

- pypdf 는 cryptography 가 없으면 AES 를 못 함 → 윈도우에 들어 있는 bcrypt.dll(CNG)을 불러 AES 함수 자리를 채움 (용량 0)
- vendor/pypdf 파일은 고치지 않음. install() 이 실행 중인 pypdf 모듈의 함수만 바꿔 끼움
  (pypdf._encryption 이 이름으로 가져다 쓰므로 그쪽도 같이 바꿈)
- 암호·열쇠는 로그에 남기지 않음
로그: bin\\log\\4Dir.log [QE.pdfcrypt] (부품을 끼웠다는 것만)
"""
import ctypes
import logging
import secrets

PDFCRYPT_VER = "1.0.0"
log = logging.getLogger("QE.pdfcrypt")
ALGORITHM = "AES-256"
BLOCK = 16
_dll = None
_algs = {}


def _check(st, what):
    if st != 0:
        raise OSError(f"bcrypt {what} 0x{st & 0xFFFFFFFF:08x}")


def _alg(mode):
    """AES 알고리즘 손잡이 (mode = 'CBC' | 'ECB'), 프로그램이 끝날 때까지 씀"""
    global _dll
    if _dll is None:
        d = ctypes.WinDLL("bcrypt")
        vp, ul, pul = ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)
        d.BCryptOpenAlgorithmProvider.argtypes = [ctypes.POINTER(vp), ctypes.c_wchar_p, ctypes.c_wchar_p, ul]
        d.BCryptSetProperty.argtypes = [vp, ctypes.c_wchar_p, vp, ul, ul]
        d.BCryptGenerateSymmetricKey.argtypes = [vp, ctypes.POINTER(vp), vp, ul, ctypes.c_char_p, ul, ul]
        for f in (d.BCryptEncrypt, d.BCryptDecrypt):
            f.argtypes = [vp, ctypes.c_char_p, ul, vp, vp, ul, vp, ul, pul, ul]
        d.BCryptDestroyKey.argtypes = [vp]
        for f in (d.BCryptOpenAlgorithmProvider, d.BCryptSetProperty, d.BCryptGenerateSymmetricKey, d.BCryptEncrypt, d.BCryptDecrypt, d.BCryptDestroyKey):
            f.restype = ctypes.c_long
        _dll = d
    if mode not in _algs:
        h = ctypes.c_void_p()
        _check(_dll.BCryptOpenAlgorithmProvider(ctypes.byref(h), "AES", None, 0), "open")
        v = ctypes.create_unicode_buffer("ChainingMode" + mode)
        _check(_dll.BCryptSetProperty(h, "ChainingMode", ctypes.cast(v, ctypes.c_void_p), ctypes.sizeof(v), 0), "mode")
        _algs[mode] = h
    return _algs[mode]


def _aes(mode, key, iv, data, enc):
    if len(data) % BLOCK:
        raise ValueError("AES: 길이가 16의 배수가 아님")
    if not data:
        return b""
    alg = _alg(mode)
    h = ctypes.c_void_p()
    _check(_dll.BCryptGenerateSymmetricKey(alg, ctypes.byref(h), None, 0, bytes(key), len(key), 0), "key")
    try:
        out = ctypes.create_string_buffer(len(data))
        n = ctypes.c_ulong()
        ivb = ctypes.create_string_buffer(bytes(iv), BLOCK) if iv is not None else None   # 부를 때마다 값이 바뀌는 자리 → 사본
        fn = _dll.BCryptEncrypt if enc else _dll.BCryptDecrypt
        _check(fn(h, bytes(data), len(data), None, ivb, BLOCK if ivb is not None else 0, out, len(data), ctypes.byref(n), 0), "crypt")
        return out.raw[: n.value]
    finally:
        _dll.BCryptDestroyKey(h)


def aes_ecb_encrypt(key, data):
    return _aes("ECB", key, None, data, True)


def aes_ecb_decrypt(key, data):
    return _aes("ECB", key, None, data, False)


def aes_cbc_encrypt(key, iv, data):
    return _aes("CBC", key, iv, data, True)


def aes_cbc_decrypt(key, iv, data):
    return _aes("CBC", key, iv, data, False)


def install():
    """pypdf 에 끼워 넣기 (여러 번 불러도 됨). cryptography 가 있는 PC 에서도 같은 길로 — 개발 PC 와 배포판이 다르게 돌지 않게"""
    import pypdf._crypt_providers as cp
    import pypdf._encryption as en
    if getattr(en, "_4dir_cng", False):
        return

    class CryptAES(cp.CryptBase):
        def __init__(self, key):
            self.key = bytes(key)

        def encrypt(self, data):
            iv = secrets.token_bytes(BLOCK)
            pad = BLOCK - len(data) % BLOCK
            return iv + aes_cbc_encrypt(self.key, iv, bytes(data) + bytes([pad]) * pad)

        def decrypt(self, data):
            iv, data = data[:BLOCK], data[BLOCK:]
            data = data[: len(data) // BLOCK * BLOCK]
            if not data:
                return b""
            d = aes_cbc_decrypt(self.key, iv, data)
            n = d[-1]
            return d[:-n] if 1 <= n <= BLOCK else d   # 채움 값이 틀린 파일은 자르지 않음

    new = {"CryptAES": CryptAES, "aes_ecb_encrypt": aes_ecb_encrypt, "aes_ecb_decrypt": aes_ecb_decrypt,
           "aes_cbc_encrypt": aes_cbc_encrypt, "aes_cbc_decrypt": aes_cbc_decrypt}
    for m in (cp, en):
        for k, v in new.items():
            setattr(m, k, v)
    en._4dir_cng = True
    log.info("PDF 암호 부품 끼움 (윈도우 bcrypt) PDFCRYPT_VER %s", PDFCRYPT_VER)

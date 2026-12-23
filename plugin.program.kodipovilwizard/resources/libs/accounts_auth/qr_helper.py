# -*- coding: utf-8 -*-
"""QR codes made on the device: script.module.qrcode builds the matrix, a few lines of stdlib write the PNG (no PIL).

A verification link carries the user's one-time code, so it is never sent to a web service that draws QR codes. Every image gets
a new file name, because Kodi's texture cache would show the previous picture for a name it has already seen; cleanup() deletes them.
"""
import os
import struct
import time
import zlib

PREFIX = 'povil_hub_qr_'


def png_from_matrix(matrix, border=4, target=480):
    """A grey-scale PNG of a square matrix of truthy (black) / falsy (white) modules, with a quiet zone of `border` modules.
    A module is a whole number of pixels: as many as fit in `target`, at least 3."""
    size = len(matrix) + 2 * border
    scale = max(3, target // size)
    white, black = b'\xff' * scale, b'\x00' * scale
    side = white * border
    blank = b'\x00' + white * size                      # filter type 0, then one white pixel row
    rows = [blank] * (border * scale)
    for line in matrix:
        rows += [b'\x00' + side + b''.join(black if cell else white for cell in line) + side] * scale
    rows += [blank] * (border * scale)

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size * scale, size * scale, 8, 0, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(b''.join(rows), 6)) + chunk(b'IEND', b''))


def _matrix(text):
    import qrcode
    code = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    code.add_data(text)
    code.make(fit=True)
    return code.get_matrix()


def png_bytes(text):
    """The PNG of `text` in memory (a web page can serve it as it is). Raises when script.module.qrcode is missing."""
    return png_from_matrix(_matrix(text))


def _folder():
    import xbmcvfs
    return xbmcvfs.translatePath('special://temp/')


def make_qr(text):
    """Write the QR of `text` to a new file and return its path, or '' (show the link and the code as text then)."""
    path = os.path.join(_folder(), '%s%d.png' % (PREFIX, time.time_ns()))
    try:
        data = png_bytes(text)
        with open(path, 'wb') as handle:
            handle.write(data)
        return path
    except Exception as exc:
        try:
            from resources.libs.host_repairs import kodi_utils
            kodi_utils.log('qr_helper: no QR image (%s)' % type(exc).__name__, level='WARNING')     # never the text itself
        except Exception:
            pass
        return ''


def cleanup(path=None):
    """Delete one QR image, or every one of ours when `path` is None (when the window opens, and when it closes)."""
    try:
        folder = _folder()
        names = os.listdir(folder) if path is None else [os.path.basename(path)]
    except OSError:
        return
    for name in names:
        if name.startswith(PREFIX) and name.endswith('.png'):
            try:
                os.remove(os.path.join(folder, name))
            except OSError:
                pass

import struct

def enc_varint(n):
    n = int(n)
    if n < 0:
        n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)

def f_varint(num, val):
    if val is None:
        return b""
    return enc_varint((num << 3) | 0) + enc_varint(val)

def f_bool(num, val):
    if not val:
        return b""
    return enc_varint((num << 3) | 0) + b"\x01"

def f_bool_always(num, val):
    return enc_varint((num << 3) | 0) + (b"\x01" if val else b"\x00")

def f_fixed32(num, val):
    if not val:
        return b""
    return enc_varint((num << 3) | 5) + struct.pack("<I", val)

def f_double(num, val):
    return enc_varint((num << 3) | 1) + struct.pack("<d", float(val))

def f_bytes(num, val):
    if not val:
        return b""
    if isinstance(val, str):
        val = val.encode("utf-8")
    return enc_varint((num << 3) | 2) + enc_varint(len(val)) + val

def dec_varint(buf, pos):
    res = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7
    raise ValueError("truncated varint")

def decode_fields(buf):
    """Returns dict {field_num: [values...]} with raw varint/bytes/fixed values."""
    out = {}
    pos = 0
    n = len(buf)
    while pos < n:
        tag, pos = dec_varint(buf, pos)
        fnum = tag >> 3
        wt = tag & 7
        if wt == 0:
            val, pos = dec_varint(buf, pos)
        elif wt == 1:
            val = buf[pos:pos + 8]
            pos += 8
        elif wt == 2:
            ln, pos = dec_varint(buf, pos)
            val = buf[pos:pos + ln]
            pos += ln
        elif wt == 5:
            val = buf[pos:pos + 4]
            pos += 4
        else:
            break
        out.setdefault(fnum, []).append(val)
    return out

def get_str(fields, fnum, default=""):
    vals = fields.get(fnum)
    if not vals:
        return default
    return vals[-1].decode("utf-8", errors="replace")

def get_int(fields, fnum, default=0):
    vals = fields.get(fnum)
    if not vals:
        return default
    return vals[-1]

def get_strs(fields, fnum):
    return [v.decode("utf-8", errors="replace") for v in fields.get(fnum, ())]
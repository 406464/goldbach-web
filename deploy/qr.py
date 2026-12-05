"""QR codes for the community tiles.

Pure-Python encoder (byte mode, error correction level H) plus an SVG renderer that
keeps a brand badge in the centre. The site renders the tiles from the invite URLs in
`web/qr-invites.json`, which also supplies the frontend release publisher.

`matrix_payload` packs the same matrix for the browser, which draws the tile itself
(`deploy/discussion.js`), so a page view ships a few hundred bytes of data instead of
an image request. The SVG renderer stays as the no-JavaScript fallback.
"""

import base64

# Error correction level H: 30% of the codewords can be restored, which leaves room for
# the centre badge. Blocks are (count, data codewords per block) in group order.
_BLOCKS = {
    1: (17, ((1, 9),)),
    2: (28, ((1, 16),)),
    3: (22, ((2, 13),)),
    4: (16, ((4, 9),)),
    5: (22, ((2, 11), (2, 12))),
    6: (28, ((4, 15),)),
    7: (26, ((4, 13), (1, 14))),
    8: (26, ((4, 14), (2, 15))),
    9: (24, ((4, 12), (4, 13))),
    10: (28, ((6, 15), (2, 16))),
    11: (33, ((4, 17), (4, 18))),
    12: (28, ((7, 14), (4, 15))),
}
_ALIGNMENT = {
    2: (6, 18), 3: (6, 22), 4: (6, 26), 5: (6, 30), 6: (6, 34),
    7: (6, 22, 38), 8: (6, 24, 42), 9: (6, 26, 46), 10: (6, 28, 50),
    11: (6, 30, 54), 12: (6, 32, 58),
}
_REMAINDER = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0, 11: 0, 12: 0}
_MAX_VERSION = max(_BLOCKS)
_FORMAT_BITS = 0b10  # level H


def _gf_tables():
    exp, log = [0] * 512, [0] * 256
    value = 1
    for i in range(255):
        exp[i] = value
        log[value] = i
        value <<= 1
        if value & 0x100:
            value ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_EXP, _LOG = _gf_tables()


def _multiply(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _generator(degree):
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        for j, coefficient in enumerate(poly):
            nxt[j] ^= coefficient
            nxt[j + 1] ^= _multiply(coefficient, _EXP[i])
        poly = nxt
    return poly


def _reed_solomon(data, length):
    generator = _generator(length)
    remainder = [0] * length
    for byte in data:
        factor = byte ^ remainder[0]
        remainder = remainder[1:] + [0]
        for i, coefficient in enumerate(generator[1:]):
            remainder[i] ^= _multiply(coefficient, factor)
    return remainder


def _bch(value, generator):
    shift = generator.bit_length() - 1
    result = value << shift
    while result.bit_length() >= generator.bit_length():
        result ^= generator << (result.bit_length() - generator.bit_length())
    return (value << shift) | result


def _format_bits(mask):
    return _bch((_FORMAT_BITS << 3) | mask, 0x537) ^ 0x5412


def _version_bits(version):
    return _bch(version, 0x1F25)


def _capacity(version):
    ec_length, groups = _BLOCKS[version]
    return sum(count * size for count, size in groups)


def _codewords(text, version):
    payload = text.encode("utf-8")
    count_bits = 8 if version <= 9 else 16
    if len(payload) > (1 << count_bits) - 1:
        raise ValueError("payload too long for the QR version")
    bits = "0100" + format(len(payload), f"0{count_bits}b") + "".join(format(b, "08b") for b in payload)
    total = _capacity(version) * 8
    if len(bits) > total:
        raise ValueError("payload does not fit")
    bits += "0" * min(4, total - len(bits))
    bits += "0" * ((-len(bits)) % 8)
    data = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    data += [0xEC, 0x11] * ((_capacity(version) - len(data)) // 2)
    if len(data) < _capacity(version):
        data.append(0xEC)

    ec_length, groups = _BLOCKS[version]
    blocks, eccs, offset = [], [], 0
    for count, size in groups:
        for _ in range(count):
            block = data[offset:offset + size]
            offset += size
            blocks.append(block)
            eccs.append(_reed_solomon(block, ec_length))
    result = []
    for i in range(max(len(block) for block in blocks)):
        result.extend(block[i] for block in blocks if i < len(block))
    for i in range(ec_length):
        result.extend(ecc[i] for ecc in eccs)
    return result


def _function_modules(version):
    size = 17 + 4 * version
    modules = [[None] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def reserve(row, column, dark):
        modules[row][column] = dark
        reserved[row][column] = True

    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        for row in range(-1, 8):
            for column in range(-1, 8):
                r, c = top + row, left + column
                if 0 <= r < size and 0 <= c < size:
                    reserve(r, c, 0 <= row <= 6 and 0 <= column <= 6
                            and (row in (0, 6) or column in (0, 6)
                                 or (2 <= row <= 4 and 2 <= column <= 4)))
    for i in range(8, size - 8):
        reserve(6, i, i % 2 == 0)
        reserve(i, 6, i % 2 == 0)
    centres = _ALIGNMENT.get(version, ())
    for row in centres:
        for column in centres:
            if (row, column) in ((centres[0], centres[0]), (centres[0], centres[-1]), (centres[-1], centres[0])):
                continue
            for r in range(-2, 3):
                for c in range(-2, 3):
                    reserve(row + r, column + c, max(abs(r), abs(c)) != 1)
    reserve(size - 8, 8, True)
    for i in range(9):
        if not reserved[8][i]:
            reserve(8, i, False)
        if not reserved[i][8]:
            reserve(i, 8, False)
    for i in range(8):
        if not reserved[8][size - 1 - i]:
            reserve(8, size - 1 - i, False)
        if not reserved[size - 1 - i][8]:
            reserve(size - 1 - i, 8, False)
    if version >= 7:
        bits = _version_bits(version)
        for i in range(18):
            bit = bool(bits >> i & 1)
            reserve(size - 11 + i % 3, i // 3, bit)
            reserve(i // 3, size - 11 + i % 3, bit)
    return modules, reserved


def _masks(row, column):
    return (
        (row + column) % 2 == 0,
        row % 2 == 0,
        column % 3 == 0,
        (row + column) % 3 == 0,
        (row // 2 + column // 3) % 2 == 0,
        (row * column) % 2 + (row * column) % 3 == 0,
        ((row * column) % 2 + (row * column) % 3) % 2 == 0,
        ((row + column) % 2 + (row * column) % 3) % 2 == 0,
    )


def _penalty(modules):
    size = len(modules)
    score = 0
    for line in list(modules) + [list(column) for column in zip(*modules)]:
        run, previous = 1, line[0]
        for value in line[1:]:
            if value == previous:
                run += 1
                continue
            if run >= 5:
                score += 3 + run - 5
            run, previous = 1, value
        if run >= 5:
            score += 3 + run - 5
        window = "".join("1" if value else "0" for value in line)
        score += 40 * (window.count("10111010000") + window.count("00001011101"))
    for row in range(size - 1):
        for column in range(size - 1):
            block = (modules[row][column], modules[row][column + 1],
                     modules[row + 1][column], modules[row + 1][column + 1])
            if len(set(block)) == 1:
                score += 3
    dark = sum(sum(1 for value in row if value) for row in modules)
    score += 10 * abs(dark * 100 // (size * size) - 50) // 5
    return score


def encode(text, *, version=None, mask=None):
    """Return the QR matrix (list of rows of booleans) for `text`."""
    if version is None:
        version = next((v for v in sorted(_BLOCKS) if len(text.encode("utf-8")) + 3 <= _capacity(v)), None)
        if version is None:
            raise ValueError(f"payload needs more than version {_MAX_VERSION} at level H")
    if version not in _BLOCKS:
        raise ValueError(f"unsupported QR version {version}")
    modules, reserved = _function_modules(version)
    size = len(modules)

    stream = "".join(format(codeword, "08b") for codeword in _codewords(text, version))
    stream += "0" * _REMAINDER[version]
    index, upward, column = 0, True, size - 1
    while column > 0:
        if column == 6:
            column -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for c in (column, column - 1):
                if reserved[row][c]:
                    continue
                modules[row][c] = stream[index] == "1"
                index += 1
        upward = not upward
        column -= 2

    best, best_score = None, None
    for candidate_mask in range(8) if mask is None else (mask,):
        candidate = [[bool(value) if reserved[r][c] else bool(value) != _masks(r, c)[candidate_mask]
                      for c, value in enumerate(line)]
                     for r, line in enumerate(modules)]
        bits = _format_bits(candidate_mask)
        for i in range(15):
            bit = bool(bits >> i & 1)
            if i < 6:
                candidate[i][8] = bit
            elif i == 6:
                candidate[7][8] = bit
            elif i == 7:
                candidate[8][8] = bit
            elif i == 8:
                candidate[8][7] = bit
            else:
                candidate[8][14 - i] = bit
            if i < 8:
                candidate[8][size - 1 - i] = bit
            else:
                candidate[size - 15 + i][8] = bit
        score = _penalty(candidate)
        if best_score is None or score < best_score:
            best, best_score = candidate, score
    return best


# Simple Icons 13.21.0 (CC0), the same mark as deploy/wechat.svg.
_WECHAT_PATH = ("M8.691 2.188C3.891 2.188 0 5.476 0 9.53c0 2.212 1.17 4.203 3.002 5.55a.59.59 0 0 1 .213.665l-.39 1.48c-.019.07-.048.141-.048.213 0 .163.13.295.29.295a.326.326 0 0 0 .167-.054l1.903-1.114a.864.864 0 0 1 .717-.098 10.16 10.16 0 0 0 2.837.403c.276 0 .543-.027.811-.05-.857-2.578.157-4.972 1.932-6.446 1.703-1.415 3.882-1.98 5.853-1.838-.576-3.583-4.196-6.348-8.596-6.348zM5.785 5.991c.642 0 1.162.529 1.162 1.18a1.17 1.17 0 0 1-1.162 1.178A1.17 1.17 0 0 1 4.623 7.17c0-.651.52-1.18 1.162-1.18zm5.813 0c.642 0 1.162.529 1.162 1.18a1.17 1.17 0 0 1-1.162 1.178 1.17 1.17 0 0 1-1.162-1.178c0-.651.52-1.18 1.162-1.18zm5.34 2.867c-1.797-.052-3.746.512-5.28 1.786-1.72 1.428-2.687 3.72-1.78 6.22.942 2.453 3.666 4.229 6.884 4.229.826 0 1.622-.12 2.361-.336a.722.722 0 0 1 .598.082l1.584.926a.272.272 0 0 0 .14.047c.134 0 .24-.111.24-.247 0-.06-.023-.12-.038-.177l-.327-1.233a.582.582 0 0 1-.023-.156.49.49 0 0 1 .201-.398C23.024 18.48 24 16.82 24 14.98c0-3.21-2.931-5.837-6.656-6.088V8.89c-.135-.01-.27-.027-.407-.03zm-2.53 3.274c.535 0 .969.44.969.982a.976.976 0 0 1-.969.983.976.976 0 0 1-.969-.983c0-.542.434-.982.97-.982zm4.844 0c.535 0 .969.44.969.982a.976.976 0 0 1-.969.983.976.976 0 0 1-.969-.983c0-.542.434-.982.97-.982z")
# Simplified penguin silhouette in a 24x24 box, drawn for this project.
_PENGUIN_PATH = ("M12 3.1c-3 0-5.1 2.2-5.1 5.1 0 1 .2 1.9.6 2.7-1.5 1.1-2.6 2.8-3.1 4.9-.2.8.6 1.2 1.2.7l1.6-1.3c.1 1 .4 1.9.8 2.7h8c.4-.8.7-1.7.8-2.7l1.6 1.3c.6.5 1.4.1 1.2-.7-.5-2.1-1.6-3.8-3.1-4.9.4-.8.6-1.7.6-2.7 0-2.9-2.1-5.1-5.1-5.1z"
                 "M8.4 19.3h7.2c.3 0 .5.3.4.6l-.3 1c-.1.3-.3.4-.6.4H8.9c-.3 0-.5-.1-.6-.4l-.3-1c-.1-.3.1-.6.4-.6z")
_CORE_PATH = "M12 1.5c1.1 5.3 3.7 7.9 9 9-5.3 1.1-7.9 3.7-9 9-1.1-5.3-3.7-7.9-9-9 5.3-1.1 7.9-3.7 9-9z"

_BADGES = {
    "wechat": {"path": _WECHAT_PATH, "fill": "#ffffff", "background": "#000000"},
    "qq": {"path": _PENGUIN_PATH, "fill": "#ffffff", "background": "#59b5f6"},
    "core": {"path": _CORE_PATH, "fill": "#e3c580", "background": "#17231e"},
}

# Each invite keeps the look of the picture it replaces.
STYLES = {
    "plain": {"modules": "square", "dark": "#000000", "finders": "square", "badge": None},
    "wechat": {"modules": "rounded", "dark": "#000000", "finders": "rounded", "badge": "wechat"},
    "qq": {"modules": "dot", "dot": 0.47, "gradient": ("#67e1ee", "#67b2f6", "#b3aaf4"), "finders": "ring", "badge": "qq"},
}


def _number(value):
    return f"{value:.3f}".rstrip("0").rstrip(".")


def _rounded_module(x, y, radius):
    edge = 1 - 2 * radius
    return (f"M{_number(x + radius)} {_number(y)}h{_number(edge)}"
            f"a{_number(radius)} {_number(radius)} 0 0 1 {_number(radius)} {_number(radius)}"
            f"v{_number(edge)}a{_number(radius)} {_number(radius)} 0 0 1 {_number(-radius)} {_number(radius)}"
            f"h{_number(-edge)}a{_number(radius)} {_number(radius)} 0 0 1 {_number(-radius)} {_number(-radius)}"
            f"v{_number(-edge)}a{_number(radius)} {_number(radius)} 0 0 1 {_number(radius)} {_number(-radius)}z")


def _dot_module(x, y, radius):
    return (f"M{_number(x + 0.5 - radius)} {_number(y + 0.5)}"
            f"a{_number(radius)} {_number(radius)} 0 1 0 {_number(2 * radius)} 0"
            f"a{_number(radius)} {_number(radius)} 0 1 0 {_number(-2 * radius)} 0z")


def _in_finder(row, column, size):
    return (row < 7 and column < 7) or (row < 7 and column >= size - 7) or (row >= size - 7 and column < 7)


def svg(text, *, style="plain", quiet=3, label=None):
    """Return an SVG document for `text` in the given style."""
    look = STYLES[style]
    modules = encode(text)
    size = len(modules)
    units = size + 2 * quiet
    fill = look["dark"] if "gradient" not in look else "url(#qr-gradient)"
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {units} {units}" width="{units * 8}" height="{units * 8}"'
        + (f' role="img" aria-label="{label}"' if label else "")
        + '><rect width="100%" height="100%" fill="#ffffff"/>',
    ]
    if "gradient" in look:
        stops = "".join(f'<stop offset="{index / (len(look["gradient"]) - 1)}" stop-color="{colour}"/>'
                        for index, colour in enumerate(look["gradient"]))
        parts.append(f'<defs><linearGradient id="qr-gradient" gradientUnits="userSpaceOnUse"'
                     f' x1="0" y1="0" x2="{units}" y2="{units}">{stops}</linearGradient></defs>')

    path = []
    for row, line in enumerate(modules):
        for column, value in enumerate(line):
            if not value or (look["finders"] != "square" and _in_finder(row, column, size)):
                continue
            x, y = column + quiet, row + quiet
            if look["modules"] == "rounded":
                path.append(_rounded_module(x, y, 0.3))
            elif look["modules"] == "dot":
                path.append(_dot_module(x, y, look.get("dot", 0.47)))
            else:
                path.append(f"M{x} {y}h1v1h-1z")
    parts.append(f'<path fill="{fill}" d="{"".join(path)}"/>')

    if look["finders"] != "square":
        for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
            x, y = left + quiet, top + quiet
            if look["finders"] == "ring":
                centre_x, centre_y = _number(x + 3.5), _number(y + 3.5)
                parts.append(f'<circle cx="{centre_x}" cy="{centre_y}" r="3.5" fill="{fill}"/>'
                             f'<circle cx="{centre_x}" cy="{centre_y}" r="2.45" fill="#ffffff"/>'
                             f'<circle cx="{centre_x}" cy="{centre_y}" r="1.5" fill="{fill}"/>')
            else:
                parts.append(f'<rect x="{x}" y="{y}" width="7" height="7" rx="1.6" fill="{fill}"/>'
                             f'<rect x="{x + 1}" y="{y + 1}" width="5" height="5" rx="1" fill="#ffffff"/>'
                             f'<rect x="{x + 2}" y="{y + 2}" width="3" height="3" rx="0.6" fill="{fill}"/>')

    if look["badge"]:
        mark = _BADGES[look["badge"]]
        side = max(6, round(size * 0.22))
        centre, pad = units / 2, 0.9
        outer = side + 2 * pad
        parts.append(
            f'<rect x="{_number(centre - outer / 2)}" y="{_number(centre - outer / 2)}"'
            f' width="{_number(outer)}" height="{_number(outer)}" rx="{_number(outer * 0.24)}" fill="#ffffff"/>'
            f'<rect x="{_number(centre - side / 2)}" y="{_number(centre - side / 2)}" width="{side}" height="{side}"'
            f' rx="{_number(side * 0.22)}" fill="{mark["background"]}"/>'
            f'<svg x="{_number(centre - side / 2)}" y="{_number(centre - side / 2)}" width="{side}" height="{side}" viewBox="0 0 24 24">'
            f'<path fill="{mark["fill"]}" d="{mark["path"]}"/></svg>'
        )
    parts.append("</svg>")
    return "".join(parts)


def matrix_payload(text):
    """Return (base64 matrix, size) so a browser can draw the code without an image request.

    The matrix is packed row-major, most significant bit first, and padded to whole bytes.
    """
    modules = encode(text)
    size = len(modules)
    bits = "".join("1" if value else "0" for row in modules for value in row)
    packed = bytes(int(bits[i:i + 8].ljust(8, "0"), 2) for i in range(0, len(bits), 8))
    return base64.b64encode(packed).decode("ascii"), size


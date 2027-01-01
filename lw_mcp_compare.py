"""Comparing a picture with the scene, for lw_compare_image (PLAN.md "Comparing
with a picture").

Windows decodes and scales the pictures, so any format it can show works and
nothing has to be installed. The rest is plain Python on rows of pixels.
"""
import os
import struct
import subprocess
import zlib

ACROSS = 3          # the picture is measured in 3 x 3 parts
_GAP = 4
_STRONGEST = 0.05   # outlines: at most this part of the pixels
_WEAKEST = 24       # and none weaker than this

# The paths come in through the environment, so no quoting can go wrong. Phones
# store photos lying down with a note on how to turn them (tag 274).
_DECODE = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationCore, WindowsBase
$stream = [IO.File]::OpenRead($env:LWMCP_PICTURE)
try {
  $frame = [Windows.Media.Imaging.BitmapDecoder]::Create($stream, 'PreservePixelFormat', 'OnLoad').Frames[0]
  $turn = 1
  foreach ($query in '/app1/ifd/{ushort=274}', '/ifd/{ushort=274}') {
    try { $found = $frame.Metadata.GetQuery($query); if ($found) { $turn = [int]$found; break } } catch {}
  }
  $angle = @{3 = 180; 4 = 180; 5 = 90; 6 = 90; 7 = 270; 8 = 270}[$turn]
  $flip = $turn -in 2, 4, 5, 7
  $w = $frame.PixelWidth; $h = $frame.PixelHeight
  if ($angle -in 90, 270) { $fullW = $h; $fullH = $w } else { $fullW = $w; $fullH = $h }
  $width = [int]$env:LWMCP_WIDTH; $height = [int]$env:LWMCP_HEIGHT; $size = [int]$env:LWMCP_SIZE
  if ($size) {
    $scale = $size / [Math]::Max($fullW, $fullH)
    $width = [Math]::Max(1, [int][Math]::Round($fullW * $scale))
    $height = [Math]::Max(1, [int][Math]::Round($fullH * $scale))
  }
  $move = New-Object Windows.Media.TransformGroup
  if ($angle) { $move.Children.Add((New-Object Windows.Media.RotateTransform $angle)) }
  if ($flip) { $move.Children.Add((New-Object Windows.Media.ScaleTransform -1, 1)) }
  $turned = New-Object Windows.Media.Imaging.TransformedBitmap $frame, $move
  # Halve first: scaling a large photo in one go skips pixels.
  while ($turned.PixelWidth -ge 2 * $width -and $turned.PixelHeight -ge 2 * $height -and
         $turned.PixelWidth -gt 2 -and $turned.PixelHeight -gt 2) {
    $half = New-Object Windows.Media.ScaleTransform 0.5, 0.5
    $turned = New-Object Windows.Media.Imaging.TransformedBitmap $turned, $half
    $turned = New-Object Windows.Media.Imaging.CachedBitmap $turned, 'None', 'OnLoad'
  }
  $fit = New-Object Windows.Media.ScaleTransform ($width / $turned.PixelWidth), ($height / $turned.PixelHeight)
  $small = New-Object Windows.Media.Imaging.TransformedBitmap $turned, $fit
  $plain = New-Object Windows.Media.Imaging.FormatConvertedBitmap $small, ([Windows.Media.PixelFormats]::Bgra32), $null, 0
  $rows = $plain.PixelHeight; $columns = $plain.PixelWidth
  $bytes = New-Object byte[] ($columns * $rows * 4)
  $plain.CopyPixels($bytes, $columns * 4, 0)
  [IO.File]::WriteAllBytes($env:LWMCP_PIXELS, $bytes)
  "$fullW $fullH $columns $rows $width $height"
} finally { $stream.Dispose() }
"""


def read_picture(path, folder, size=None, width=None, height=None):
    """(rows, (width, height) of the file, None) or (None, None, reason). Each
    row is bytes of red, green, blue. `size` is the longer side to scale to;
    otherwise the picture is made exactly `width` x `height`. Transparent parts
    become grey."""
    pixels = os.path.join(folder, "pixels.raw")
    env = dict(os.environ, LWMCP_PICTURE=path, LWMCP_PIXELS=pixels, LWMCP_SIZE=str(size or 0),
               LWMCP_WIDTH=str(width or 0), LWMCP_HEIGHT=str(height or 0))
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _DECODE],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, None, "Windows could not read the picture: %s" % exc
    if done.returncode or not os.path.exists(pixels):
        lines = done.stderr.decode("utf-8", errors="replace").strip().splitlines()
        return None, None, "Windows cannot read %s as a picture%s" % (
            path, ": " + lines[0] if lines else "")
    full_w, full_h, got_w, got_h, want_w, want_h = map(int, done.stdout.split())
    with open(pixels, "rb") as handle:
        data = handle.read()
    os.remove(pixels)
    return _rows(data, got_w, got_h, want_w, want_h), (full_w, full_h), None


def _rows(data, width, height, want_w, want_h):
    """Rows of red, green, blue from blue, green, red, alpha. Rounding in the
    scaling can leave a row or column too many or too few."""
    rows = []
    for y in range(want_h):
        start = min(y, height - 1) * width * 4
        line = data[start:start + width * 4]
        alpha = line[3::4]
        row = bytearray(width * 3)
        for channel, place in ((2, 0), (1, 1), (0, 2)):
            values = line[channel::4]
            if alpha.count(255) != width:
                values = bytes((v * a + 128 * (255 - a)) // 255 for v, a in zip(values, alpha))
            row[place::3] = values
        if width < want_w:
            row += row[-3:] * (want_w - width)
        rows.append(bytes(row[:want_w * 3]))
    return rows


def png(rows):
    """PNG file of rows of red, green, blue."""
    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data)))
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", len(rows[0]) // 3, len(rows), 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(b"\0" + row for row in rows), 6))
            + chunk(b"IEND", b""))


def grey(rows):
    """Brightness of each pixel as the eye sees it, 0 to 255, in rows."""
    return [[(r * 54 + g * 183 + b * 19) >> 8 for r, g, b in zip(row[::3], row[1::3], row[2::3])]
            for row in rows]


def _blur(table):
    """Each pixel with its neighbours, which hides noise and film grain."""
    def along(line):
        padded = [line[0]] + line + [line[-1]]
        return [a + 2 * b + c for a, b, c in zip(padded, line, padded[2:])]
    table = [along(line) for line in table]
    padded = [table[0]] + table + [table[-1]]
    return [[(a + 2 * b + c) >> 4 for a, b, c in zip(*lines)]
            for lines in zip(padded, table, padded[2:])]


def outlines(table):
    """One number per row whose bits are the pixels on an outline (bit 0 is the
    left one): where brightness changes most, thinned to the crest."""
    table = _blur(_blur(table))
    height, width = len(table), len(table[0])
    steps = []
    for y in range(height):
        above, here, below = table[max(y - 1, 0)], table[y], table[min(y + 1, height - 1)]
        line = []
        for x in range(width):
            left, right = max(x - 1, 0), min(x + 1, width - 1)
            across = (above[right] + 2 * here[right] + below[right]
                      - above[left] - 2 * here[left] - below[left])
            down = (below[left] + 2 * below[x] + below[right]
                    - above[left] - 2 * above[x] - above[right])
            line.append((abs(across) + abs(down), abs(across) >= abs(down)))
        steps.append(line)
    crests = []
    for y in range(height):
        for x in range(width):
            strength, sideways = steps[y][x]
            if strength < _WEAKEST:
                continue
            if sideways:
                before = steps[y][x - 1][0] if x else 0
                after = steps[y][x + 1][0] if x + 1 < width else 0
            else:
                before = steps[y - 1][x][0] if y else 0
                after = steps[y + 1][x][0] if y + 1 < height else 0
            if strength >= before and strength > after:
                crests.append((strength, x, y))
    crests.sort(reverse=True)
    bits = [0] * height
    for _, x, y in crests[:int(width * height * _STRONGEST)]:
        bits[y] |= 1 << x
    return bits


def widen(bits, width, reach):
    """The outlines grown by `reach` pixels every way."""
    whole = (1 << width) - 1
    for _ in range(reach):
        bits = [(line | line << 1 | line >> 1) & whole for line in bits]
        bits = [line | (bits[y - 1] if y else 0) | (bits[y + 1] if y + 1 < len(bits) else 0)
                for y, line in enumerate(bits)]
    return bits


def agreement(first, second, width, reach):
    """How much of the outlines of `first` has one of `second` within `reach`
    pixels: 100 all, 0 no more than scattered lines would by chance. None when
    `first` has none or `second` is everywhere."""
    total = sum(line.bit_count() for line in first)
    near = widen(second, width, reach)
    chance = sum(line.bit_count() for line in near) / (width * len(near))
    if not total or chance >= 1:
        return None
    met = sum((a & b).bit_count() for a, b in zip(first, near)) / total
    return max(0, round(100 * (met - chance) / (1 - chance)))


def parts(rows):
    """Average (red, green, blue) of each of the 3 x 3 parts, top row first."""
    height, width = len(rows), len(rows[0]) // 3
    found = []
    for j in range(ACROSS):
        lines = rows[j * height // ACROSS:max((j + 1) * height // ACROSS, j * height // ACROSS + 1)]
        for i in range(ACROSS):
            left = i * width // ACROSS
            right = max((i + 1) * width // ACROSS, left + 1)
            block = b"".join(line[left * 3:right * 3] for line in lines)
            found.append(tuple(sum(block[c::3]) * 3 / len(block) for c in range(3)))
    return found


def brightness(color):
    """0 (black) to 100 (white) from red, green, blue of 0 to 255."""
    return round((color[0] * .2126 + color[1] * .7152 + color[2] * .0722) / 2.55)


def measure(picture, scene):
    """Numbers to steer by; `picture` and `scene` are rows of the same size."""
    width, height = len(picture[0]) // 3, len(picture)
    lines = outlines(grey(picture)), outlines(grey(scene))
    reach = max(1, round(max(width, height) * .01))
    sides = []
    for rows in (picture, scene):
        colors = parts(rows)
        sides.append({
            "brightness": [[brightness(c) for c in colors[j * ACROSS:(j + 1) * ACROSS]]
                           for j in range(ACROSS)],
            "average_color": "#%02x%02x%02x" % tuple(
                round(sum(c[k] for c in colors) / len(colors)) for k in range(3))})
    return {"picture": sides[0], "scene": sides[1], "outlines": {
        "of_picture_met_by_scene": agreement(lines[0], lines[1], width, reach),
        "of_scene_met_by_picture": agreement(lines[1], lines[0], width, reach),
        "within_pixels": reach}}, lines


def _line_panel(lines, width):
    """The picture's outlines orange, the scene's blue, white where they meet."""
    first, second = (widen(bits, width, 1) for bits in lines)
    colors = (b"\x10\x10\x14", b"\xff\x8c\x1a", b"\x2a\xa8\xff", b"\xff\xff\xff")
    return [b"".join(colors[(a >> x & 1) | (b >> x & 1) << 1] for x in range(width))
            for a, b in zip(first, second)]


def sheet(picture, scene, lines):
    """Rows of one picture: the picture and the scene above, both at half
    strength over each other and their outlines below."""
    blend = [bytes((a + b) >> 1 for a, b in zip(one, two)) for one, two in zip(picture, scene)]
    gap = b"\xff" * (_GAP * 3)
    upper = [one + gap + two for one, two in zip(picture, scene)]
    lower = [one + gap + two for one, two in
             zip(blend, _line_panel(lines, len(picture[0]) // 3))]
    return upper + [b"\xff" * len(upper[0])] * _GAP + lower

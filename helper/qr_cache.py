"""Cache the feed's module-based SVG QR images as lossless horizontal runs.

The display-paper API emits a white SVG with one black, even-odd M/L/Z path
in module coordinates. Read that narrow format without an SVG renderer or
external resources; unsupported images remain unavailable rather than becoming
an incorrect QR. The four-module quiet zone is added by the display renderer.
"""
import hashlib
import logging
import re
from pathlib import Path
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

import requests

from helper.json_utils import atomic_write_json, load_json_file

MAX_QR_BYTES = 256 * 1024
SVG = "{http://www.w3.org/2000/svg}"
LOG = logging.getLogger(__name__)


def svg_qr(data):
    if len(data) > MAX_QR_BYTES or b"<!" in data:
        raise ValueError("Unsupported QR SVG")
    root = ET.fromstring(data)
    if root.tag != SVG + "svg" or len(root) != 2:
        raise ValueError("Unsupported QR SVG structure")
    background, group = root
    if (background.tag != SVG + "rect" or background.get("fill") != "#ffffff"
            or group.tag != SVG + "g" or len(group) != 1):
        raise ValueError("Unsupported QR SVG background")
    scale = re.fullmatch(r"scale\((\d+(?:\.\d+)?)\)", group.get("transform", ""))
    inner = group[0]
    if (not scale or inner.tag != SVG + "g" or inner.get("transform") != "translate(0,0)"
            or len(inner) != 1):
        raise ValueError("Unsupported QR SVG transform")
    path = inner[0]
    if (path.tag != SVG + "path" or path.get("fill") != "#000000"
            or path.get("fill-rule") != "evenodd" or path.get("transform")):
        raise ValueError("Unsupported QR SVG path")
    width = float(root.get("width", "0"))
    factor = float(scale[1])
    if factor <= 0 or width != float(root.get("height", "0")):
        raise ValueError("QR must be square")
    size = round(width / factor)
    if not 21 <= size <= 177 or (size - 21) % 4 or abs(size * factor - width) > .1:
        raise ValueError("Invalid QR module size")
    source = path.get("d", "")
    if not re.fullmatch(r"(?:M\d+ \d+(?:L\d+ \d+)+Z)+", source):
        raise ValueError("Unsupported QR path commands")
    edges = []
    for polygon in source.split("Z")[:-1]:
        points = [(int(x), int(y)) for x, y in re.findall(r"[ML](\d+) (\d+)", polygon)]
        for (x1, y1), (x2, y2) in zip(points, points[1:] + points[:1]):
            if not all(0 <= v <= size for v in (x1, y1, x2, y2)) or (x1 != x2 and y1 != y2):
                raise ValueError("QR path is not on the module grid")
            if x1 == x2 and y1 != y2:
                edges.append((x1, min(y1, y2), max(y1, y2)))
    runs = []
    for y in range(size):
        crossings = sorted(x for x, top, bottom in edges if top <= y < bottom)
        if len(crossings) % 2:
            raise ValueError("Unclosed QR path")
        runs.extend([left, y, right-left] for left, right in zip(crossings[::2], crossings[1::2]) if right > left)
    if not runs:
        raise ValueError("Empty QR image")
    return {"size": size, "runs": runs}


def qr_path(directory, url):
    return Path(directory) / (hashlib.sha256(url.encode()).hexdigest() + ".json")


def cached_qr(directory, url):
    value = load_json_file(qr_path(directory, url))
    if not isinstance(value, dict):
        return None
    size, runs = value.get("size"), value.get("runs")
    if (type(size) is not int or not 21 <= size <= 177 or (size-21) % 4
            or not isinstance(runs, list) or not 0 < len(runs) <= size*size):
        return None
    for run in runs:
        if (not isinstance(run, list) or len(run) != 3 or any(type(v) is not int for v in run)
                or not 0 <= run[0] < size or not 0 <= run[1] < size or not 0 < run[2] <= size-run[0]):
            return None
    return value


def sync_qr_cache(records, directory, timeout=10):
    """Called only by the background refresh worker; retry missing QR images."""
    urls = dict.fromkeys(row["qr_url"] for row in records if row.get("qr_url"))
    if not urls:
        return
    with requests.Session() as session:
        for url in urls:
            if cached_qr(directory, url):
                continue
            try:
                parsed = urlsplit(url)
                if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
                    raise ValueError("Invalid QR URL")
                with session.get(url, timeout=timeout, stream=True) as response:
                    response.raise_for_status()
                    data = bytearray()
                    for chunk in response.iter_content(8192):
                        data.extend(chunk)
                        if len(data) > MAX_QR_BYTES:
                            raise ValueError("QR image exceeds size limit")
                atomic_write_json(qr_path(directory, url), svg_qr(bytes(data)), indent=None)
            except (requests.RequestException, OSError, ValueError, ET.ParseError) as error:
                LOG.warning("QR image unavailable for %s: %s", url, error)

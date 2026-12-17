"""编码嗅探（纯标准库移植自 playback/codec.js）。

不依赖 ffprobe：从 MPEG-TS 的 PMT stream_type / NAL 单元，或 fMP4 的
ftyp/stsd fourcc 判断视频编码。另提供占位图/错误页识别（lines.js
的 isImageOrText）以及 TS 包边界定位（_seg_probe.js 的 findTsOffset）。

对外接口:
    detect_codec(data: bytes) -> str   # 'hevc' | 'h264' | 'unknown'
    detect(data: bytes) -> dict|None   # 更详细的 {codec, hevc, label, container}
    is_placeholder(data: bytes) -> bool
    find_ts_offset(buf: bytes) -> int
    map_codec(fourcc: str) -> dict
"""
from __future__ import annotations

TS_PACKET = 188


def map_codec(fourcc: str) -> dict:
    """与 JS mapCodec 一致：返回 {codec, hevc, label}。"""
    if fourcc in ("hvc1", "hev1"):
        return {"codec": "hevc", "hevc": True, "label": "H.265/HEVC"}
    if fourcc == "avc1":
        return {"codec": "h264", "hevc": False, "label": "H.264/AVC"}
    if fourcc == "av01":
        return {"codec": "av1", "hevc": False, "label": "AV1"}
    if fourcc == "vp09":
        return {"codec": "vp9", "hevc": False, "label": "VP9"}
    return {"codec": fourcc, "hevc": False, "label": fourcc}


def detect_from_mp4(buf: bytes) -> dict | None:
    """fMP4：在头部找 ftyp/stsd 的 fourcc（JS 为前若干字节子串搜索）。"""
    try:
        s = buf.decode("latin-1")
    except Exception:
        return None
    for fourcc in ("hvc1", "hev1", "avc1", "av01", "vp09"):
        if fourcc in s:
            return map_codec(fourcc)
    return None


def detect_from_ts(buf: bytes) -> dict | None:
    """TS 流：逐 188 字节包扫描 PMT（table_id=0x02）的 ES 循环。"""
    n = len(buf)
    off = 0
    while off + TS_PACKET <= n:
        if buf[off] != 0x47:
            off += TS_PACKET
            continue
        pusi = bool(buf[off + 1] & 0x40)
        if not pusi:
            off += TS_PACKET
            continue
        afc = (buf[off + 3] >> 4) & 0x3
        p = off + 4
        if afc == 2:  # 仅 adaptation field，无载荷
            off += TS_PACKET
            continue
        if afc == 3:
            p += 1 + buf[off + 4]
        if p + 1 >= off + TS_PACKET:
            off += TS_PACKET
            continue
        pointer = buf[p]
        start = p + 1 + pointer
        if start + 12 >= off + TS_PACKET:
            off += TS_PACKET
            continue
        if buf[start] != 0x02:  # 只处理 PMT
            off += TS_PACKET
            continue

        section_len = ((buf[start + 1] & 0x0F) << 8) | buf[start + 2]
        q = start + 12
        infolen = ((buf[q - 2] & 0x0F) << 8) | buf[q - 1]
        q += infolen
        end = min(start + 3 + section_len - 4, off + TS_PACKET)
        while q + 5 <= end:
            st = buf[q]
            eslen = ((buf[q + 3] & 0x0F) << 8) | buf[q + 4]
            if st == 0x24:      # HEVC
                return map_codec("hvc1")
            if st == 0x1B:      # H.264
                return map_codec("avc1")
            if st == 0x33 or st == 0x42:  # AV1
                return map_codec("av01")
            q += 5 + eslen
            if eslen == 0:
                break
        off += TS_PACKET
    return None


def detect_from_ts_nal(buf: bytes) -> dict | None:
    """无 PMT 时逐 TS 包扫 NAL 起始码 00 00 01，按 NAL type 计票。"""
    hevc_votes = 0
    h264_votes = 0
    n = len(buf)
    off = 0
    while off + TS_PACKET <= n:
        if buf[off] != 0x47:
            off += TS_PACKET
            continue
        afc = (buf[off + 3] >> 4) & 0x3
        p = off + 4
        if afc == 2:
            off += TS_PACKET
            continue
        if afc == 3:
            l = buf[off + 4]
            if not l:
                off += TS_PACKET
                continue
            p += 1 + l
        if p + 6 >= off + TS_PACKET:
            off += TS_PACKET
            continue
        q = p
        limit = off + TS_PACKET - 6
        while q < limit:
            if buf[q] == 0 and buf[q + 1] == 0 and buf[q + 2] == 1:
                b = buf[q + 3]
                hevc_type = (b >> 1) & 0x3F
                if hevc_type in (32, 33, 34):       # VPS/SPS/PPS：HEVC 强特征
                    hevc_votes += 2
                elif hevc_type in (19, 20, 21):
                    hevc_votes += 1
                h264_type = b & 0x1F
                if h264_type in (7, 8, 5):          # SPS/PPS/IDR：H.264 强特征
                    h264_votes += 1
                break  # 每个包只看第一个起始码
            q += 1
        off += TS_PACKET
    if hevc_votes >= 2 and hevc_votes > h264_votes:
        return map_codec("hvc1")
    if h264_votes >= 2 and h264_votes >= hevc_votes:
        return map_codec("avc1")
    return None


def is_placeholder(buf: bytes) -> bool:
    """lines.js isImageOrText：PNG/JPEG/GIF/WebP 图片头或 HTML/XML/JSON 文本。"""
    if not buf or len(buf) < 8:
        return True
    if buf[0] == 0x89 and buf[1] == 0x50 and buf[2] == 0x4E and buf[3] == 0x47:
        return True
    if buf[0] == 0xFF and buf[1] == 0xD8 and buf[2] == 0xFF:
        return True
    if buf[0] == 0x47 and buf[1] == 0x49 and buf[2] == 0x46:
        return True
    if buf[0] == 0x52 and buf[1] == 0x49 and buf[2] == 0x46 and buf[3] == 0x46:
        return True
    head = buf[:64].decode("utf-8", "replace").lstrip().lower()
    if head.startswith("<") or head.startswith("{") or head.startswith("["):
        return True
    return False


def find_ts_offset(buf: bytes) -> int:
    """_seg_probe.js/codec.js findTsOffset：连续 >=3 个 188 字节 0x47 包的起点。"""
    if not buf:
        return -1
    limit = min(len(buf), 8192)
    for p in range(limit):
        if buf[p] != 0x47:
            continue
        ok_packets = 1
        for n in (1, 2, 3):
            at = p + n * TS_PACKET
            if at >= len(buf):
                break
            if buf[at] != 0x47:
                ok_packets = 0
                break
            ok_packets = n + 1
        if ok_packets >= 3:
            return p
    return -1


def detect(buf: bytes | None) -> dict | None:
    """返回详细探测结果（含 container 字段），与 JS detectFromBytes 对应。"""
    if not buf or len(buf) < 16:
        return None
    if buf[0] == 0x47:
        found = detect_from_ts(buf) or detect_from_ts_nal(buf)
        if found:
            found["container"] = "ts"
        return found
    # 偏移 0 可能是伪装头，ftyp 不一定在字节 4；前 64 字节内扫一次
    if len(buf) > 8:
        head = buf[:64].decode("latin-1", "replace")
        if "ftyp" in head or buf[4:8] == b"ftyp":
            found = detect_from_mp4(buf)
            if found:
                found["container"] = "mp4"
                return found
    return None


def detect_codec(data: bytes | None) -> str:
    """核心简接口：'hevc' / 'h264' / 'unknown'。"""
    found = detect(data)
    if found:
        codec = found.get("codec")
        if codec == "hevc":
            return "hevc"
        if codec == "h264":
            return "h264"
    return "unknown"

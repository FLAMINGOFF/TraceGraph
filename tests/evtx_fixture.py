"""Produce a tiny, fully synthetic EVTX file with one inline BinXML record."""
import struct
import zlib


def synthetic_evtx():
    header = bytearray(4096)
    struct.pack_into("<8sQQQIHHHH", header, 0, b"ElfFile\0", 0, 0, 2, 128, 1, 3, 4096, 1)
    struct.pack_into("<I", header, 124, zlib.crc32(header[:120]))
    xml = bytearray(b"\x0f\x01\x01\x00")

    def element(tag, children):
        xml.append(1)
        offset = len(xml)
        xml.extend(b"\0" * 4)
        start = len(xml)
        # An inline name record follows its chunk-relative offset.
        xml.extend(struct.pack("<IIHH", 512 + 24 + start + 4, 0, 0, len(tag)))
        xml.extend(tag.encode("utf-16-le") + b"\0\0")
        xml.append(2)
        if isinstance(children, str):
            xml.extend(struct.pack("<BBH", 5, 1, len(children)) + children.encode("utf-16-le"))
        else:
            for child, value in children.items():
                element(child, value)
        xml.append(4)
        struct.pack_into("<I", xml, offset, len(xml) - start)

    element("Event", {"System": {
        "EventID": "4624", "Computer": "offline", "EventRecordID": "1", "Channel": "Security",
        "TimeCreated": "2024-06-01T10:15:00.0000000Z", "Provider": "Microsoft-Windows-Security-Auditing",
    }})
    xml.append(0)
    xml.extend(b"\0" * ((-len(xml) - 28) % 8))
    length = len(xml) + 28
    record = struct.pack("<IIQQ", 0x2a2a, length, 1, 133617105000000000) + xml + struct.pack("<I", length)
    chunk = bytearray(65536)
    chunk[512:512 + length] = record
    struct.pack_into("<8sQQQQIIII", chunk, 0, b"ElfChnk\0", 1, 1, 1, 1, 128, 512,
                     512 + length, zlib.crc32(record))
    struct.pack_into("<I", chunk, 124, zlib.crc32(chunk[:120] + chunk[128:512]))
    return bytes(header + chunk)

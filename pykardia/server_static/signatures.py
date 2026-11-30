"""Generated file-type signatures. Regenerate with scripts/generate_server_mime.mjs."""

from pykardia.server_static.probe import Probe, asar, brand, masked, tar


async def confident(p: Probe) -> str | None:
    """Match confident signatures in upstream order."""
    b = (await p.peek(12)).ljust(4100, b"\0")
    if b.startswith(b"BM"):
        return "image/bmp"
    if b.startswith(b"\x0bw"):
        return "audio/vnd.dolby.dd-raw"
    if b.startswith(b"x\x01"):
        return "application/x-apple-diskimage"
    if b.startswith(b"MZ"):
        return "application/x-msdownload"
    if b.startswith(b"%!"):
        b = (await p.peek(24)).ljust(4100, b"\0")
        if b.startswith(b"PS-Adobe-", 2) and b.startswith(b" EPSF-", 14):
            return "application/eps"
        return "application/postscript"
    if b.startswith(b"\x1f\xa0") or b.startswith(b"\x1f\x9d"):
        return "application/x-compress"
    if b.startswith(b"\xc7q"):
        return "application/x-cpio"
    if b.startswith(b"`\xea"):
        return "application/x-arj"
    if b.startswith(b"\xef\xbb\xbf"):
        await p.skip(3)
        return await confident(p)
    if b.startswith(b"GIF"):
        return "image/gif"
    if b.startswith(b"II\xbc"):
        return "image/vnd.ms-photo"
    if b.startswith(b"\x1f\x8b\x08"):
        return "application/gzip"
    if b.startswith(b"BZh"):
        return "application/x-bzip2"
    if b.startswith(b"ID3"):
        await p.skip(6)
        size = await p.read(4)
        await p.skip((size[0] << 21) | (size[1] << 14) | (size[2] << 7) | (size[3] & 127))
        return await detect(p)
    if b.startswith(b"MP+"):
        return "audio/x-musepack"
    if ((b[0] == 67) or (b[0] == 70)) and b.startswith(b"WS", 1):
        return "application/x-shockwave-flash"
    if b.startswith(b"\xff\xd8\xff"):
        if b.startswith(b"\xf7", 3):
            return "image/jls"
        return "image/jpeg"
    if b.startswith(b"Obj\x01"):
        return "application/avro"
    if b.startswith(b"FLIF"):
        return "image/flif"
    if b.startswith(b"8BPS"):
        return "image/vnd.adobe.photoshop"
    if b.startswith(b"MPCK"):
        return "audio/x-musepack"
    if b.startswith(b"FORM"):
        return "audio/aiff"
    if b.startswith(b"icns"):
        return "image/icns"
    if b.startswith(b"PK\x03\x04"):
        return await p.zip()
    if b.startswith(b"OggS"):
        return await p.ogg()
    if (b.startswith(b"PK") and (((b[2] == 3) or (b[2] == 5)) or (b[2] == 7))) and (
        ((b[3] == 4) or (b[3] == 6)) or (b[3] == 8)
    ):
        return "application/zip"
    if b.startswith(b"MThd"):
        return "audio/midi"
    if b.startswith(b"wOFF") and (b.startswith(b"\x00\x01\x00\x00", 4) or b.startswith(b"OTTO", 4)):
        return "font/woff"
    if b.startswith(b"wOF2") and (b.startswith(b"\x00\x01\x00\x00", 4) or b.startswith(b"OTTO", 4)):
        return "font/woff2"
    if b.startswith(b"\xd4\xc3\xb2\xa1") or b.startswith(b"\xa1\xb2\xc3\xd4"):
        return "application/vnd.tcpdump.pcap"
    if b.startswith(b"DSD "):
        return "audio/x-dsf"
    if b.startswith(b"LZIP"):
        return "application/x-lzip"
    if b.startswith(b"fLaC"):
        return "audio/x-flac"
    if b.startswith(b"BPG\xfb"):
        return "image/bpg"
    if b.startswith(b"wvpk"):
        return "audio/wavpack"
    if b.startswith(b"%PDF"):
        return await p.pdf()
    if b.startswith(b"\x00asm"):
        return "application/wasm"
    if b.startswith(b"II"):
        if value := await p.tiff(b, "little"):
            return value
    if b.startswith(b"MM"):
        if value := await p.tiff(b, "big"):
            return value
    if b.startswith(b"MAC "):
        return "audio/ape"
    if b.startswith(b"\x1aE\xdf\xa3"):
        return await p.ebml()
    if b.startswith(b"SQLi"):
        return "application/x-sqlite3"
    if b.startswith(b"NES\x1a"):
        return "application/x-nintendo-nes-rom"
    if b.startswith(b"Cr24"):
        return "application/x-google-chrome-extension"
    if b.startswith(b"MSCF") or b.startswith(b"ISc("):
        return "application/vnd.ms-cab-compressed"
    if b.startswith(b"\xed\xab\xee\xdb"):
        return "application/x-rpm"
    if b.startswith(b"\xc5\xd0\xd3\xc6"):
        return "application/eps"
    if b.startswith(b"(\xb5/\xfd"):
        return "application/zstd"
    if b.startswith(b"\x7fELF"):
        return "application/x-elf"
    if b.startswith(b"!BDN"):
        return "application/vnd.ms-outlook"
    if b.startswith(b"PAR1"):
        return "application/x-parquet"
    if b.startswith(b"ttcf"):
        return "font/collection"
    if b.startswith(b"\xcf\xfa\xed\xfe"):
        return "application/x-mach-binary"
    if b.startswith(b"\x04\x22M\x18"):
        return "application/x-lz4"
    if b.startswith(b"OTTO\x00"):
        return "font/otf"
    if b.startswith(b"#!AMR"):
        return "audio/amr"
    if b.startswith(b"{\x5crtf"):
        return "application/rtf"
    if b.startswith(b"FLV\x01"):
        return "video/x-flv"
    if b.startswith(b"IMPM"):
        return "audio/x-it"
    if (
        (
            (
                (
                    (
                        (
                            (
                                (
                                    (
                                        (b.startswith(b"-lh0-", 2) or b.startswith(b"-lh1-", 2))
                                        or b.startswith(b"-lh2-", 2)
                                    )
                                    or b.startswith(b"-lh3-", 2)
                                )
                                or b.startswith(b"-lh4-", 2)
                            )
                            or b.startswith(b"-lh5-", 2)
                        )
                        or b.startswith(b"-lh6-", 2)
                    )
                    or b.startswith(b"-lh7-", 2)
                )
                or b.startswith(b"-lzs-", 2)
            )
            or b.startswith(b"-lz4-", 2)
        )
        or b.startswith(b"-lz5-", 2)
    ) or b.startswith(b"-lhd-", 2):
        return "application/x-lzh-compressed"
    if b.startswith(b"\x00\x00\x01\xba"):
        if masked(b, b"!", 4, b"\xf1"):
            return "video/MP1S"
        if masked(b, b"D", 4, b"\xc4"):
            return "video/MP2P"
    if b.startswith(b"ITSF"):
        return "application/vnd.ms-htmlhelp"
    if b.startswith(b"\xca\xfe\xba\xbe"):
        return "application/java-vm"
    if b.startswith(b".RMF"):
        return "application/vnd.rn-realmedia"
    if b.startswith(b"DRACO"):
        return "application/vnd.google.draco"
    if b.startswith(b"\xfd7zXZ\x00"):
        return "application/x-xz"
    if b.startswith(b"<?xml "):
        return "application/xml"
    if b.startswith(b"7z\xbc\xaf'\x1c"):
        return "application/x-7z-compressed"
    if b.startswith(b"Rar!\x1a\x07") and ((b[6] == 0) or (b[6] == 1)):
        return "application/x-rar-compressed"
    if b.startswith(b"solid "):
        return "model/stl"
    if b.startswith(b"AC"):
        if b[2:6].strip().isdigit() and 1000 <= int(b[2:6]) <= 1050:
            return "image/vnd.dwg"
    if b.startswith(b"070707"):
        return "application/x-cpio"
    if b.startswith(b"BLENDER"):
        return "application/x-blender"
    if b.startswith(b"!<arch>"):
        await p.skip(8)
        return (
            "application/x-deb"
            if await p.read(13) == b"debian-binary"
            else "application/x-unix-archive"
        )
    if b.startswith(b"WEBVTT") and (b[6] in (10, 13, 9, 32, 0)):
        return "text/vtt"
    if b.startswith(b"\x89PNG\x0d\x0a\x1a\x0a"):
        return await p.png()
    if b.startswith(b"ARROW1\x00\x00"):
        return "application/x-apache-arrow"
    if b.startswith(b"glTF\x02\x00\x00\x00"):
        return "model/gltf-binary"
    if (
        (b.startswith(b"free", 4) or b.startswith(b"mdat", 4)) or b.startswith(b"moov", 4)
    ) or b.startswith(b"wide", 4):
        return "video/quicktime"
    if b.startswith(b"IIRO\x08\x00\x00\x00\x18"):
        return "image/x-olympus-orf"
    if b.startswith(b"gimp xcf "):
        return "image/x-xcf"
    if b.startswith(b"ftyp", 4) and ((b[8] & 96) != 0):
        return brand(b[8:12])
    if b.startswith(b"RIFF"):
        if b.startswith(b"WEBP", 8):
            return "image/webp"
        if b.startswith(b"AVI", 8):
            return "video/vnd.avi"
        if b.startswith(b"WAVE", 8):
            return "audio/wav"
        if b.startswith(b"QLCM", 8):
            return "audio/qcelp"
    if b.startswith(b"IIU\x00\x18\x00\x00\x00\x88\xe7t\xd8"):
        return "image/x-panasonic-rw2"
    if b.startswith(b"0&\xb2u\x8ef\xcf\x11\xa6\xd9"):
        return await p.asf()
    if b.startswith(b"\xabKTX 11\xbb\x0d\x0a\x1a\x0a"):
        return "image/ktx"
    if (b.startswith(b"~\x10\x04") or b.startswith(b"~\x18\x04")) and b.startswith(b"0MIE", 4):
        return "application/x-mie"
    if b.startswith(b"'\x0a\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00", 2):
        return "application/x-esri-shape"
    if b.startswith(b"\xffO\xffQ"):
        return "image/j2c"
    if b.startswith(b"\x00\x00\x00\x0cjP  \x0d\x0a\x87\x0a"):
        await p.skip(20)
        return {
            b"jp2 ": "image/jp2",
            b"jpx ": "image/jpx",
            b"jpm ": "image/jpm",
            b"mjp2": "image/mj2",
        }.get(await p.read(4))
    if b.startswith(b"\xff\x0a") or b.startswith(b"\x00\x00\x00\x0cJXL \x0d\x0a\x87\x0a"):
        return "image/jxl"
    if b.startswith(b"\xfe\xff"):
        if b.startswith(b"\x00<\x00?\x00x\x00m\x00l", 2):
            return "application/xml"
        return None
    if b.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "application/x-cfb"
    b = (await p.peek(256)).ljust(4100, b"\0")
    if b.startswith(b"acsp", 36):
        return "application/vnd.iccprofile"
    if b.startswith(b"**ACE", 7) and b.startswith(b"**", 12):
        return "application/x-ace-compressed"
    if b.startswith(b"BEGIN:"):
        if b.startswith(b"VCARD", 6):
            return "text/vcard"
        if b.startswith(b"VCALENDAR", 6):
            return "text/calendar"
    if b.startswith(b"FUJIFILMCCD-RAW"):
        return "image/x-fujifilm-raf"
    if b.startswith(b"Extended Module:"):
        return "audio/x-xm"
    if b.startswith(b"Creative Voice File"):
        return "audio/x-voc"
    if b.startswith(b"\x04\x00\x00\x00") and (len(b) >= 16):
        if asar(b):
            return "application/x-asar"
    if b.startswith(b"\x06\x0e+4\x02\x05\x01\x01\x0d\x01\x02\x01\x01\x02"):
        return "application/mxf"
    if b.startswith(b"SCRM", 44):
        return "audio/x-s3m"
    if b.startswith(b"G") and b.startswith(b"G", 188):
        return "video/mp2t"
    if b.startswith(b"G", 4) and b.startswith(b"G", 196):
        return "video/mp2t"
    if b.startswith(b"BOOKMOBI", 60):
        return "application/x-mobipocket-ebook"
    if b.startswith(b"DICM", 128):
        return "application/dicom"
    if b.startswith(b"L\x00\x00\x00\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00F"):
        return "application/x.ms.shortcut"
    if b.startswith(b"book\x00\x00\x00\x00mark\x00\x00\x00\x00"):
        return "application/x.apple.alias"
    if b.startswith(b"Kaydara FBX Binary  \x00"):
        return "application/x.autodesk.fbx"
    if b.startswith(b"LP", 34) and (
        (b.startswith(b"\x00\x00\x01", 8) or b.startswith(b"\x01\x00\x02", 8))
        or b.startswith(b"\x02\x00\x02", 8)
    ):
        return "application/vnd.ms-fontobject"
    if b.startswith(b"\x06\x06\xed\xf5\xd8\x1dF\xe5\xbd1\xef\xe7\xfet\xb7\x1d"):
        return "application/x-indesign"
    b = (await p.peek(512)).ljust(4100, b"\0")
    if tar(b):
        return "application/x-tar"
    if b.startswith(b"\xff\xfe"):
        if b.startswith(b"<\x00?\x00x\x00m\x00l\x00", 2):
            return "application/xml"
        if b.startswith(
            b"\xff\x0eS\x00k\x00e\x00t\x00c\x00h\x00U\x00p\x00 \x00M\x00o\x00d\x00e\x00l\x00", 2
        ):
            return "application/vnd.sketchup.skp"
        return None
    if b.startswith(b"-----BEGIN PGP MESSAGE-----"):
        return "application/pgp-encrypted"
    return None


async def imprecise(p: Probe) -> str | None:
    """Match imprecise signatures in upstream order."""
    b = (await p.peek(8)).ljust(4100, b"\0")
    if b.startswith(b"\x00\x00\x01\xba") or b.startswith(b"\x00\x00\x01\xb3"):
        return "video/mpeg"
    if b.startswith(b"\x00\x01\x00\x00\x00"):
        return "font/ttf"
    if b.startswith(b"\x00\x00\x01\x00"):
        return "image/x-icon"
    if b.startswith(b"\x00\x00\x02\x00"):
        return "image/x-icon"
    if (len(b) >= 2) and masked(b, b"\xff\xe0", 0, b"\xff\xe0"):
        if masked(b, b"\x10", 1, b"\x16"):
            if masked(b, b"\x08", 1, b"\x08"):
                return "audio/aac"
            return "audio/aac"
        if masked(b, b"\x02", 1, b"\x06"):
            return "audio/mpeg"
        if masked(b, b"\x04", 1, b"\x06"):
            return "audio/mpeg"
        if masked(b, b"\x06", 1, b"\x06"):
            return "audio/mpeg"
    return None


async def detect(p: Probe) -> str | None:
    """Try weaker signatures only while still at the original stream position."""
    pos = p.position
    mime = await confident(p)
    return mime if mime or p.position != pos else await imprecise(p)

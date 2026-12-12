"""Correction de checksums.

Chaque famille d'ECU utilise ses propres algorithmes (souvent plusieurs
blocs, parfois signés cryptographiquement — RSA sur MG1/MD1/SIMOS18 récents,
qui ne peuvent PAS être corrigés par logiciel seul : il faut un outil de
lecture/écriture qui gère le patch de signature).

Ce module fournit :
- des algorithmes génériques configurables (somme 8/16/32 bits, complément,
  CRC16/CRC32) appliqués à des blocs décrits dans un profil ;
- une détection automatique : recherche d'un mot de checksum stocké qui
  correspond à un algorithme connu sur une plage donnée.
"""
from __future__ import annotations

import binascii
import struct
from dataclasses import dataclass, asdict, field
from typing import Optional

import numpy as np

from .binfile import EcuBinary


def _crc16_ccitt(data: bytes, init: int = 0xFFFF) -> int:
    crc = init
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


ALGORITHMS = {
    "sum8": lambda d: int(np.frombuffer(d, np.uint8).sum(dtype=np.uint64)) & 0xFF,
    "sum16_le": lambda d: int(np.frombuffer(d[:len(d) // 2 * 2], "<u2").sum(dtype=np.uint64)) & 0xFFFF,
    "sum16_be": lambda d: int(np.frombuffer(d[:len(d) // 2 * 2], ">u2").sum(dtype=np.uint64)) & 0xFFFF,
    "sum32_le": lambda d: int(np.frombuffer(d[:len(d) // 4 * 4], "<u4").sum(dtype=np.uint64)) & 0xFFFFFFFF,
    "sum32_be": lambda d: int(np.frombuffer(d[:len(d) // 4 * 4], ">u4").sum(dtype=np.uint64)) & 0xFFFFFFFF,
    "crc32": lambda d: binascii.crc32(d) & 0xFFFFFFFF,
    "crc16_ccitt": _crc16_ccitt,
}
WIDTH = {"sum8": 1, "sum16_le": 2, "sum16_be": 2, "sum32_le": 4, "sum32_be": 4, "crc32": 4, "crc16_ccitt": 2}


@dataclass
class ChecksumBlock:
    start: int
    end: int                 # exclusif
    store_at: int
    algorithm: str = "crc32"
    store_endian: str = "le"
    complement: bool = False  # stocke ~valeur
    name: str = ""

    def compute(self, data: bytes | bytearray) -> int:
        region = bytes(data[self.start:self.end])
        # La zone de stockage est neutralisée si elle est dans la plage
        w = WIDTH[self.algorithm]
        if self.start <= self.store_at < self.end:
            rel = self.store_at - self.start
            region = region[:rel] + b"\x00" * w + region[rel + w:]
        v = ALGORITHMS[self.algorithm](region)
        if self.complement:
            v = (~v) & ((1 << (8 * w)) - 1)
        return v

    def stored(self, data: bytes | bytearray) -> int:
        w = WIDTH[self.algorithm]
        raw = bytes(data[self.store_at:self.store_at + w])
        return int.from_bytes(raw, "little" if self.store_endian == "le" else "big")

    def verify(self, data) -> bool:
        return self.compute(data) == self.stored(data)

    def correct(self, ecu: EcuBinary) -> bool:
        v = self.compute(ecu.data)
        w = WIDTH[self.algorithm]
        old = self.stored(ecu.data)
        ecu.data[self.store_at:self.store_at + w] = v.to_bytes(w, "little" if self.store_endian == "le" else "big")
        return old != v

    def to_dict(self):
        from .maps import plain
        return plain(asdict(self))


@dataclass
class ChecksumReport:
    blocks: list[dict] = field(default_factory=list)
    corrected: int = 0
    warnings: list[str] = field(default_factory=list)


SIGNED_FAMILIES = {"MG1", "MD1"}


def correct_all(ecu: EcuBinary, blocks: list[ChecksumBlock], family: str = "") -> ChecksumReport:
    rep = ChecksumReport()
    if family in SIGNED_FAMILIES:
        rep.warnings.append(
            f"{family} : calculateur à signature cryptographique. La correction de checksum "
            "logicielle ne suffit pas, utilisez un outil de flash qui gère la signature.")
    if not blocks:
        rep.warnings.append("Aucun bloc de checksum défini pour ce calculateur : le fichier modifié "
                            "doit être corrigé par votre outil d'écriture (KESS, KTAG, Autotuner, "
                            "Flex...) ou par un profil checksum ECUTech.")
    for b in blocks:
        before = b.verify(ecu.original)
        changed = b.correct(ecu)
        rep.blocks.append(dict(name=b.name or f"0x{b.start:X}-0x{b.end:X}", algorithm=b.algorithm,
                               original_valid=before, changed=changed, valid=b.verify(ecu.data)))
        rep.corrected += int(changed)
    return rep


def autodetect(ecu: EcuBinary, max_candidates: int = 10) -> list[ChecksumBlock]:
    """Recherche de checksums globaux sur le fichier d'origine : pour chaque
    algorithme, calcule la valeur sur [0, fin) en neutralisant chaque position
    candidate aux extrémités du fichier et dans les 64 Ko de tête.

    Stratégie volontairement bornée (positions alignées sur 4 octets dans
    les zones d'en-tête/fin) pour rester rapide.
    """
    data = ecu.original
    n = len(data)
    found: list[ChecksumBlock] = []
    regions = [(0, min(n, 0x400)), (max(0, n - 0x400), n)]
    # Algorithmes additifs : on peut calculer en O(1) par position
    sums = {}
    if n % 2 == 0:
        for e in ("le", "be"):
            sums[f"sum16_{e}"] = (np.frombuffer(data, ("<" if e == "le" else ">") + "u2"), 0xFFFF)
    if n % 4 == 0:
        for e in ("le", "be"):
            sums[f"sum32_{e}"] = (np.frombuffer(data, ("<" if e == "le" else ">") + "u4"), 0xFFFFFFFF)
    for algo, (arr, mask) in sums.items():
        total = int(arr.sum(dtype=np.uint64))
        w = arr.itemsize
        for lo, hi in regions:
            for pos in range(lo - lo % w, hi - w + 1, w):
                stored = int(arr[pos // w])
                expected = (total - stored) & mask
                for comp in (False, True):
                    val = (~expected) & mask if comp else expected
                    if val == stored and stored not in (0, mask):
                        found.append(ChecksumBlock(0, n, pos, algo, algo[-2:], comp, f"{algo} global"))
                if len(found) >= max_candidates:
                    return found
    # CRC32 en fin de fichier / de bloc de 64 Ko
    for blk_end in sorted({n, *range(0x10000, n + 1, 0x10000)}):
        pos = blk_end - 4
        if pos < 4:
            continue
        crc = binascii.crc32(data[: pos] + b"\x00" * 4 + data[pos + 4: blk_end]) & 0xFFFFFFFF
        for e in ("le", "be"):
            stored = struct.unpack("<I" if e == "le" else ">I", data[pos:pos + 4])[0]
            if stored == crc:
                found.append(ChecksumBlock(0, blk_end, pos, "crc32", e, False, f"CRC32 0-0x{blk_end:X}"))
        if len(found) >= max_candidates:
            break
    return found


def blocks_from_dicts(items: Optional[list[dict]]) -> list[ChecksumBlock]:
    return [ChecksumBlock(**d) for d in (items or [])]

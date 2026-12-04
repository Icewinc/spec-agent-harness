"""Deterministic ESP32 serial panic log parser.

Targets Xtensa ESP32 output from ESP-IDF v4.x and v5.x. The module is pure:
no file, subprocess, environment or network access.

Addresses are kept as plain integers. ELF symbolisation is explicitly out of
scope — resolving them would require the matching build artefact, which this
gate does not have.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

_GURU_RE = re.compile(
    r"Guru Meditation Error:\s*Core\s+(\d+)\s+panic'ed\s*\((?P<reason>.+?)\)"
)
_ABORT_RE = re.compile(
    r"abort\(\) was called at PC\s+(0x[0-9a-fA-F]+)\s+on core\s+(\d+)"
)
_REGISTER_RE = re.compile(
    r"\b(?P<name>[A-Z][A-Z0-9_/]*)\s*:\s*(?P<value>0x[0-9a-fA-F]+)"
)
_BACKTRACE_PAIR_RE = re.compile(r"(0x[0-9a-fA-F]+):(0x[0-9a-fA-F]+)")
_IDF_VERSION_RE = re.compile(r"ESP-IDF\s+(v?\d+\.\d+(?:\.\d+)?)")
_CHIP_REV_RE = re.compile(r"ESP-ROM:\s*(\S+)")

# RISC-V parts print these instead of EXCCAUSE/EXCVADDR and emit no
# ``Backtrace:`` line, so Xtensa rules must not be applied to them.
_RISCV_MARKERS = ("MCAUSE", "MTVAL", "MEPC", "MTVEC")

# Errata identifiers look like CPU-3.21 / WDT-3.15 / TWAI-3.13.1 / RTC-126.
# Register names such as EXCCAUSE or EXCVADDR never carry a numeric suffix and
# so cannot be mistaken for a code.
_ERRATA_CODE_RE = re.compile(r"\b([A-Z]{2,6}-\d{1,3}(?:\.\d{1,3}){0,2})\b")


class PanicReport(BaseModel):
    """Structured result of parsing an ESP32 panic log."""

    core_id: int | None = None
    panic_kind: str = "unknown"
    guru_reason: str | None = None
    exccause: int | None = None
    excvaddr: int | None = None
    pc: int | None = None
    backtrace_addrs: list[tuple[int, int]] = Field(default_factory=list)
    chip_rev: str | None = None
    idf_version: str | None = None
    parse_incomplete: bool = False
    incomplete_reason: str | None = None


def _parse_hex(token: str) -> int | None:
    try:
        return int(token, 16)
    except ValueError:
        return None


def _registers(raw_log: str) -> dict[str, int]:
    found: dict[str, int] = {}
    for match in _REGISTER_RE.finditer(raw_log):
        value = _parse_hex(match.group("value"))
        if value is not None:
            found.setdefault(match.group("name"), value)
    return found


def _backtrace(raw_log: str) -> list[tuple[int, int]]:
    pairs: list[tuple[int, int]] = []
    for line in raw_log.splitlines():
        if "Backtrace" not in line:
            continue
        for match in _BACKTRACE_PAIR_RE.finditer(line):
            pc = _parse_hex(match.group(1))
            sp = _parse_hex(match.group(2))
            if pc is not None and sp is not None:
                pairs.append((pc, sp))
    return pairs


def parse_panic(raw_log: str) -> PanicReport:
    """Parse an ESP32 serial panic log into a structured report."""
    if not raw_log.strip():
        return PanicReport(
            parse_incomplete=True,
            incomplete_reason="empty log",
        )

    if any(marker in raw_log for marker in _RISCV_MARKERS):
        return PanicReport(
            panic_kind="unknown",
            parse_incomplete=True,
            incomplete_reason=(
                "RISC-V panic format (MCAUSE/MTVAL); only Xtensa ESP32 output "
                "is supported"
            ),
        )

    registers = _registers(raw_log)
    backtrace = _backtrace(raw_log)
    idf_match = _IDF_VERSION_RE.search(raw_log)
    chip_match = _CHIP_REV_RE.search(raw_log)

    guru = _GURU_RE.search(raw_log)
    abort = _ABORT_RE.search(raw_log)

    if guru is not None:
        return _guru_report(
            raw_log=raw_log,
            guru=guru,
            registers=registers,
            backtrace=backtrace,
            idf_version=idf_match.group(1) if idf_match else None,
            chip_rev=chip_match.group(1) if chip_match else None,
        )
    if abort is not None:
        return _abort_report(
            abort=abort,
            registers=registers,
            backtrace=backtrace,
            idf_version=idf_match.group(1) if idf_match else None,
            chip_rev=chip_match.group(1) if chip_match else None,
        )

    return PanicReport(
        panic_kind="unknown",
        backtrace_addrs=backtrace,
        idf_version=idf_match.group(1) if idf_match else None,
        chip_rev=chip_match.group(1) if chip_match else None,
        parse_incomplete=True,
        incomplete_reason="no panic marker found",
    )


def _guru_report(
    *,
    raw_log: str,
    guru: re.Match[str],
    registers: dict[str, int],
    backtrace: list[tuple[int, int]],
    idf_version: str | None,
    chip_rev: str | None,
) -> PanicReport:
    exccause = registers.get("EXCCAUSE")
    pc = registers.get("PC")
    incomplete = exccause is None
    reason = "missing EXCCAUSE" if incomplete else None

    if "register dump" not in raw_log:
        incomplete = True
        reason = "missing register dump section"

    return PanicReport(
        core_id=int(guru.group(1)),
        panic_kind="guru",
        guru_reason=guru.group("reason"),
        exccause=exccause,
        excvaddr=registers.get("EXCVADDR"),
        pc=pc,
        backtrace_addrs=backtrace,
        chip_rev=chip_rev,
        idf_version=idf_version,
        parse_incomplete=incomplete,
        incomplete_reason=reason,
    )


def _abort_report(
    *,
    abort: re.Match[str],
    registers: dict[str, int],
    backtrace: list[tuple[int, int]],
    idf_version: str | None,
    chip_rev: str | None,
) -> PanicReport:
    return PanicReport(
        core_id=int(abort.group(2)),
        panic_kind="abort",
        pc=_parse_hex(abort.group(1)),
        exccause=registers.get("EXCCAUSE"),
        excvaddr=registers.get("EXCVADDR"),
        backtrace_addrs=backtrace,
        chip_rev=chip_rev,
        idf_version=idf_version,
        # abort() prints no register dump, so there is no exception cause code
        # to validate; the PC and backtrace are enough to attribute the fault.
        parse_incomplete=False,
    )


def extract_errata_codes(raw_log: str) -> list[str]:
    """Return the errata identifiers named in a log.

    A log can mention a code the controlled corpus does not hold — a typo, a
    code from another chip, or a fabricated one. Surfacing the codes lets the
    gate block a conclusion that would otherwise rest on a document nobody has.
    """
    seen: dict[str, None] = {}
    for match in _ERRATA_CODE_RE.finditer(raw_log):
        seen.setdefault(match.group(1), None)
    return list(seen)

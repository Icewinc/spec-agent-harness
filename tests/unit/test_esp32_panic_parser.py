"""ESP32 serial panic parser checks.

The parser targets Xtensa ESP32 output from ESP-IDF v4.x and v5.x. RISC-V parts
print ``MCAUSE``/``MTVAL`` and no ``Backtrace:`` line, so they must be rejected
explicitly rather than parsed with Xtensa rules.
"""

from __future__ import annotations

import pytest

from services.rd_gate.domain.esp32_panic import PanicReport, parse_panic

XTENSA_GURU_LOG = """\
Guru Meditation Error: Core 0 panic'ed (StoreProhibited). Exception was unhandled.
Core 0 register dump:
PC      : 0x400e14ed  PS      : 0x00060030  A0      : 0x800d0805  A1      : 0x3ffb5030
A2      : 0x00000000  A3      : 0x00000001  A4      : 0x00000001  A5      : 0x3ffb50dc
SAR     : 0x00000014  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000  LBEG    : 0x4000c46c  LEND    : 0x4000c477  LCOUNT  : 0xffffffff

Backtrace: 0x400e14ed:0x3ffb5030 0x400d0802:0x3ffb5050
"""

XTENSA_ABORT_LOG = """\
abort() was called at PC 0x400d2138 on core 0
Backtrace: 0x4008e6c0:0x3ffc1780 0x4008e8b7:0x3ffc17a0 0x400d2138:0x3ffc17c0
"""

RISCV_LOG = """\
Guru Meditation Error: Core 0 panic'ed (LoadProhibited). Exception was unhandled.
Core 0 register dump:
Stack dump detected
MEPC    : 0x4200696a  RA      : 0x4200696a  SP      : 0x3fc8f7c0  GP      : 0x3fc8b400
MSTATUS : 0x00001881  MTVEC   : 0x40380001  MCAUSE  : 0x00000005  MTVAL   : 0x00000001
"""


def test_parses_xtensa_guru_panic() -> None:
    report = parse_panic(XTENSA_GURU_LOG)

    assert isinstance(report, PanicReport)
    assert report.core_id == 0
    assert report.guru_reason == "StoreProhibited"
    assert report.exccause == 0x1D
    assert report.pc == 0x400E14ED
    assert report.excvaddr == 0x0
    assert report.panic_kind == "guru"
    assert report.parse_incomplete is False


def test_parses_backtrace_address_pairs() -> None:
    report = parse_panic(XTENSA_GURU_LOG)

    assert report.backtrace_addrs == [
        (0x400E14ED, 0x3FFB5030),
        (0x400D0802, 0x3FFB5050),
    ]


def test_parses_abort_panic_without_register_dump() -> None:
    report = parse_panic(XTENSA_ABORT_LOG)

    assert report.panic_kind == "abort"
    assert report.core_id == 0
    assert report.pc == 0x400D2138
    assert report.backtrace_addrs
    # abort() prints no register dump, so there is no exception cause code.
    assert report.exccause is None


def test_missing_exception_cause_marks_incomplete() -> None:
    truncated = """\
Guru Meditation Error: Core 1 panic'ed (LoadProhibited). Exception was unhandled.
Core 1 register dump:
PC      : 0x400e14ed  PS      : 0x00060030
"""

    report = parse_panic(truncated)

    assert report.core_id == 1
    assert report.guru_reason == "LoadProhibited"
    assert report.exccause is None
    assert report.parse_incomplete is True


def test_riscv_log_is_rejected_not_parsed_as_xtensa() -> None:
    report = parse_panic(RISCV_LOG)

    assert report.parse_incomplete is True
    assert report.exccause is None
    assert "RISC-V" in report.incomplete_reason


def test_corrupted_backtrace_marker_is_tolerated() -> None:
    log = """\
Guru Meditation Error: Core 0 panic'ed (StoreProhibited). Exception was unhandled.
Core 0 register dump:
PC      : 0x400e14ed  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000

Backtrace: 0x403e298d:0x3fcf2990 |<-CORRUPTED
"""

    report = parse_panic(log)

    assert report.backtrace_addrs == [(0x403E298D, 0x3FCF2990)]
    assert report.parse_incomplete is False


def test_extracts_idf_version_and_chip_revision_when_present() -> None:
    log = "ESP-ROM:esp32-20210327\nESP-IDF v4.4.6\n" + XTENSA_GURU_LOG

    report = parse_panic(log)

    assert report.idf_version == "v4.4.6"
    assert report.chip_rev == "esp32-20210327"


def test_empty_log_is_incomplete() -> None:
    report = parse_panic("")

    assert report.parse_incomplete is True
    assert report.panic_kind == "unknown"
    assert report.backtrace_addrs == []


def test_log_without_panic_marker_is_incomplete() -> None:
    report = parse_panic("I (1234) app: system started\nW (2345) wifi: connecting\n")

    assert report.parse_incomplete is True
    assert report.panic_kind == "unknown"


def test_addresses_stay_hexadecimal_without_symbolisation() -> None:
    """The parser must not claim ELF symbolisation it cannot perform."""
    report = parse_panic(XTENSA_GURU_LOG)

    for pc, sp in report.backtrace_addrs:
        assert isinstance(pc, int)
        assert isinstance(sp, int)


def test_core_id_from_header_wins_over_register_dump() -> None:
    log = """\
Guru Meditation Error: Core 1 panic'ed (StoreProhibited). Exception was unhandled.
Core 1 register dump:
PC      : 0x400e14ed  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000

Backtrace: 0x400e14ed:0x3ffb5030
"""

    report = parse_panic(log)

    assert report.core_id == 1


def test_parse_is_pure_and_repeatable() -> None:
    first = parse_panic(XTENSA_GURU_LOG)
    second = parse_panic(XTENSA_GURU_LOG)

    assert first == second


def test_malformed_hex_does_not_raise() -> None:
    log = """\
Guru Meditation Error: Core 0 panic'ed (StoreProhibited). Exception was unhandled.
Core 0 register dump:
PC      : not-a-number  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000

Backtrace: 0x400e14ed:0x3ffb5030
"""

    report = parse_panic(log)

    assert report.pc is None
    assert report.exccause == 0x1D


def test_multiple_backtrace_lines_are_all_collected() -> None:
    log = """\
Guru Meditation Error: Core 0 panic'ed (StoreProhibited). Exception was unhandled.
Core 0 register dump:
PC      : 0x400e14ed  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000

Backtrace: 0x400e14ed:0x3ffb5030 0x400d0802:0x3ffb5050
Backtrace: 0x400a1111:0x3ffb5060
"""

    report = parse_panic(log)

    assert len(report.backtrace_addrs) == 3


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("StoreProhibited", "StoreProhibited"),
        ("IllegalInstruction", "IllegalInstruction"),
        (
            "Cache disabled but cached memory region accessed",
            "Cache disabled but cached memory region accessed",
        ),
    ],
)
def test_guru_reason_variants(reason: str, expected: str) -> None:
    log = f"""\
Guru Meditation Error: Core 0 panic'ed ({reason}). Exception was unhandled.
Core 0 register dump:
PC      : 0x400e14ed  EXCCAUSE: 0x0000001d
EXCVADDR: 0x00000000

Backtrace: 0x400e14ed:0x3ffb5030
"""

    report = parse_panic(log)

    assert report.guru_reason == expected

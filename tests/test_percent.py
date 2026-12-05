"""Porcentajes de espacio: sin decimales, salvo cerca de 0 y de 100, donde redondear engañaría."""
from directory_commander_tux_tux.core.listing import format_percent

GIB = 1024 ** 3


def test_almost_full_drives_are_not_shown_as_full():
    assert format_percent(4.33 * GIB, 931.51 * GIB) == "0.5"  # 4 GB libres no son el 0 %
    assert format_percent(927.18 * GIB, 931.51 * GIB) == "99.5"  # ni lo ocupado el 100 %
    assert format_percent(1, 100_000) == "< 0.1" and format_percent(99_999, 100_000) == "> 99.9"


def test_the_rest_keep_whole_numbers():
    assert format_percent(50, 100) == "50" and format_percent(5, 200) == "3" and format_percent(1, 3) == "33"
    assert format_percent(0, 100) == "0" and format_percent(100, 100) == "100" and format_percent(5, 0) == "0"

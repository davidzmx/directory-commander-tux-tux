"""Al cambiar el ancho de una terminal integrada, las líneas largas se vuelven a partir: al estrechar no se pierde lo de la
derecha, y al ensanchar cada línea vuelve a ocupar sus filas de antes. En la pantalla alternativa (vim, htop) no se toca nada."""
from directory_commander_tux_tux.core.vt_screen import _WIDE_TAIL, Screen


def rows(screen: Screen) -> list[str]:
    """El historial y la pantalla, sin los espacios del final."""
    return ["".join(cell[0] for cell in line).rstrip() for line in list(screen.history) + screen.lines]


def test_narrowing_and_widening_gives_back_the_same_lines():
    screen = Screen(20, 5)
    screen.feed_text("$ echo " + "abcdefghij" * 3 + "\r\nfin\r\n$ ")
    before = rows(screen)
    screen.resize(8, 5)
    assert all(len(line) == 8 for line in screen.lines)
    assert "".join(rows(screen)).startswith("$ echo abcdefghij")  # nada se perdió por la derecha
    screen.resize(20, 5)
    assert rows(screen)[:len(before)] == before
    assert screen.display()[screen.y] == "$" and screen.x == 2  # el cursor, detrás del indicador


def test_the_cursor_stays_on_the_same_character():
    screen = Screen(10, 3)
    screen.feed_text("0123456789abcdef")  # el cursor, detrás de la «f», en la segunda fila
    screen.feed_text("\x1b[3D")  # tres a la izquierda: sobre la «d»
    screen.resize(4, 6)
    line = screen.lines[screen.y]
    assert line[screen.x][0] == "d"
    screen.resize(16, 3)
    assert screen.lines[screen.y][screen.x][0] == "d" and screen.display()[screen.y] == "0123456789abcdef"


def test_the_history_is_reflowed_too():
    screen = Screen(10, 2)
    for number in range(5):
        screen.feed_text(f"linea{number}-xxxxxxxxx\r\n")  # 15 caracteres: dos filas cada una
    screen.resize(20, 2)
    assert [row for row in rows(screen) if row] == [f"linea{number}-xxxxxxxxx" for number in range(5)]
    assert all(not line.wrapped for line in screen.history)


def test_a_wide_character_is_never_split():
    screen = Screen(6, 3)
    screen.feed_text("ab漢字漢")  # 2 + 3 letras dobles = 8 celdas
    screen.resize(5, 3)
    for line in list(screen.history) + screen.lines:
        assert line[0][0] != _WIDE_TAIL  # ninguna fila empieza con media letra
    screen.resize(10, 3)
    assert "".join(cell[0] for cell in screen.lines[0] if cell[0] != _WIDE_TAIL).rstrip() == "ab漢字漢"


def test_short_lines_and_empty_lines_keep_their_place():
    screen = Screen(10, 4)
    screen.feed_text("uno\r\n\r\ntres\r\n> ")
    screen.resize(6, 4)
    assert screen.display() == ["uno", "", "tres", ">"] and (screen.y, screen.x) == (3, 2)


def test_full_screen_programs_are_not_reflowed():
    screen = Screen(10, 3)
    screen.feed_text("\x1b[?1049h0123456789abc")
    screen.resize(5, 3)
    assert screen.display()[0] == "01234"  # se recorta: el programa se vuelve a pintar con el tamaño nuevo
    screen.feed_text("\x1b[?1049l")
    assert screen.alt is False


def test_only_height_changes_do_not_reflow():
    screen = Screen(10, 3)
    screen.feed_text("0123456789abc")
    screen.resize(10, 5)
    assert screen.display()[:2] == ["0123456789", "abc"] and screen.lines[0].wrapped

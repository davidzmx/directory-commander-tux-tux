"""El texto de los documentos de Office y los PDF, y buscar dentro de ellos: en este equipo, con `find`, sin él, en comprimidos y en servidores."""
import io
import os
import sys
import zipfile

import pytest

from directory_commander_tux_tux.core import document_text, file_search
from directory_commander_tux_tux.core.file_search import build_command, default_state, describe_command, run_search

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def office(path, members: dict) -> str:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as handle:
        handle.writestr("[Content_Types].xml", "<Types/>")
        for name, text in members.items():
            handle.writestr(name, text)
    return str(path)


def docx(path, *paragraphs: str, header: str = "") -> str:
    # Como lo guarda Word: cada palabra puede ir partida en varios trozos («runs»), con su formato entre medias.
    body = "".join(f"<w:p><w:r><w:rPr><w:b/></w:rPr><w:t>{text[:3]}</w:t></w:r><w:r><w:t xml:space=\"preserve\">{text[3:]}</w:t></w:r></w:p>"
                   for text in paragraphs)
    members = {"word/document.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {W}><w:body>{body}</w:body></w:document>'}
    if header:
        members["word/header1.xml"] = f"<w:hdr {W}><w:p><w:r><w:t>{header}</w:t></w:r></w:p></w:hdr>"
    return office(path, members)


def xlsx(path, strings: list[str], numbers: list[str]) -> str:
    shared = "".join(f"<si><t>{text}</t></si>" for text in strings)
    cells = "".join(f'<c r="A{index + 1}" t="s"><v>{index}</v></c>' for index in range(len(strings)))
    cells += "".join(f'<c r="B{index + 1}"><v>{number}</v></c>' for index, number in enumerate(numbers))
    cells += '<c r="C1"><f>SUM(B1:B9)</f><v>99</v></c><c r="D1" t="inlineStr"><is><t>en línea</t></is></c>'
    return office(path, {"xl/sharedStrings.xml": f"<sst>{shared}</sst>",
                         "xl/worksheets/sheet1.xml": f"<worksheet><sheetData><row>{cells}</row></sheetData></worksheet>"})


def odt(path, text: str) -> str:
    return office(path, {"mimetype": "application/vnd.oasis.opendocument.text",
                         "content.xml": f'<office:document-content><office:body><office:text><text:p>{text}<text:s/>final</text:p>'
                                        f'<text:p>otro <text:span>trozo</text:span></text:p></office:text></office:body></office:document-content>'})


def pptx(path, text: str) -> str:
    return office(path, {"ppt/slides/slide1.xml": f"<p:sld><p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>{text}</a:t></a:r></a:p>"
                                                  "</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
                         "ppt/slideLayouts/slideLayout1.xml": "<p:sldLayout><a:t>Haga clic para modificar</a:t></p:sldLayout>"})


def pdf_bytes(*pages: str) -> bytes:
    """Un PDF de verdad, con el texto en Helvetica, que PDFium sabe leer."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    kids = []
    for text in pages:
        lines = " ".join(f"({line}) Tj 0 -14 Td" for line in text.split("\n"))  # cada línea, más abajo
        stream = f"BT /F1 12 Tf 72 720 Td {lines} ET".encode("latin-1")
        content = len(objects) + 1
        objects.append(f"<< /Length {len(stream)} >>\nstream\n".encode("latin-1") + stream + b"\nendstream")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R "
                       "/Resources << /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + (body if isinstance(body, bytes) else body.encode("latin-1")) + b"\nendobj\n"
    start = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode() + b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{start}\n%%EOF\n".encode()
    return bytes(out)


def text_of(path) -> str:
    return "\n".join(document_text.pieces(str(path), os.path.basename(str(path))))


# ---------------------------------------------------------------- sacar el texto
def test_word_keeps_words_that_are_split_into_pieces_and_separates_paragraphs(tmp_path):
    text = text_of(docx(tmp_path / "carta.docx", "Facturación anual", "Segundo párrafo", header="Encabezado"))
    assert "Facturación anual" in text and "Segundo párrafo" in text and "Encabezado" in text
    assert "anualSeg" not in text  # cada párrafo, en su línea


def test_excel_gives_the_texts_and_numbers_not_the_indexes_or_formulas(tmp_path):
    text = text_of(xlsx(tmp_path / "cuentas.xlsx", ["manzana", "ciruela morada"], ["12.5", "7"]))
    assert "manzana" in text and "ciruela morada" in text and "12.5" in text and "en línea" in text
    assert "SUM" not in text
    assert "0" not in text.split() and "1" not in text.split()  # los números de las celdas de texto, que no se ven


def test_opendocument_and_powerpoint(tmp_path):
    assert "zanahoria final" in text_of(odt(tmp_path / "nota.odt", "zanahoria")) and "otro trozo" in text_of(tmp_path / "nota.odt")
    text = text_of(pptx(tmp_path / "charla.pptx", "murciélago"))
    assert "murciélago" in text and "Haga clic" not in text  # de las diapositivas, no de sus plantillas


def test_entities_are_decoded_and_not_expanded(tmp_path):
    bomb = '<!DOCTYPE w [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">]>'
    path = office(tmp_path / "raro.docx", {"word/document.xml": f"{bomb}<w:document {W}><w:p><w:r><w:t>Tom &amp; Jerry &#233;l &b;</w:t></w:r></w:p></w:document>"})
    text = text_of(path)
    assert "Tom & Jerry él" in text and "aaaaaaaaaa" not in text


def test_pdf_page_by_page(tmp_path):
    (tmp_path / "informe.pdf").write_bytes(pdf_bytes("Primera pagina", "La aguja esta aqui"))
    pages = list(document_text.pieces(str(tmp_path / "informe.pdf"), "informe.pdf"))
    assert len(pages) == 2 and "aguja" in pages[1]
    assert document_text.matches(pdf_bytes("hola mundo"), "x.pdf", lambda text: "mundo" in text)


def test_a_phrase_that_goes_on_in_the_next_line_of_a_pdf():
    assert document_text.matches(pdf_bytes("La aguja esta\nen el pajar"), "x.pdf", lambda text: "esta en el" in text)


def test_what_cannot_be_read_has_no_text(tmp_path):
    (tmp_path / "roto.docx").write_bytes(b"no es un zip")
    (tmp_path / "roto.pdf").write_bytes(b"%PDF-1.4 roto")
    (tmp_path / "nota.txt").write_text("aguja")
    for name in ("roto.docx", "roto.pdf", "nota.txt"):
        assert text_of(tmp_path / name) == ""


def test_a_member_is_read_only_up_to_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(document_text, "MAX_MEMBER_BYTES", 1000)
    path = docx(tmp_path / "largo.docx", "x" * 5000 + "aguja")
    assert "aguja" not in text_of(path)


def test_cancelling_stops_between_pages():
    calls = []
    found = document_text.matches(pdf_bytes("uno", "dos", "aguja"), "x.pdf", lambda text: calls.append(text) or False, lambda: len(calls) >= 1)
    assert not found and len(calls) == 1


# ---------------------------------------------------------------- buscar
@pytest.fixture
def folder(tmp_path):
    root = tmp_path / "docs"
    (root / "sub").mkdir(parents=True)
    docx(root / "carta.docx", "Querido amigo", "La aguja está en el pajar")
    xlsx(root / "sub" / "tabla.xlsx", ["aguja de coser"], ["3"])
    odt(root / "sub" / "nota.odt", "sin nada")
    (root / "informe.pdf").write_bytes(pdf_bytes("Portada", "Una AGUJA"))
    (root / "plano.txt").write_text("una aguja en texto")
    (root / "otro.txt").write_text("nada")
    # Un .docx que no lo es: con el texto a la vista. Al mirarlo como documento, no se encuentra (no tiene texto que sacar).
    (root / "falso.docx").write_text("aguja")
    return root


def spec(root, **changes):
    state = default_state()
    state["roots"] = [str(root)]
    state["exclude"] = []
    state.update(changes)
    return state


def names_of(found):
    return sorted(os.path.basename(path) for path in found.paths)


FOUND = ["carta.docx", "informe.pdf", "plano.txt", "tabla.xlsx"]


def test_the_text_is_found_inside_documents(folder):
    assert names_of(run_search(spec(folder, content={**default_state()["content"], "text": "aguja"}))) == FOUND


def test_without_the_option_documents_are_read_as_bytes(folder):
    found = names_of(run_search(spec(folder, content={**default_state()["content"], "text": "aguja"}, documents=False)))
    assert found == ["falso.docx", "informe.pdf", "plano.txt"]  # este PDF guarda el texto sin comprimir: grep lo ve, como en los bytes


def test_without_find_the_same(folder, monkeypatch):
    monkeypatch.setattr(file_search, "uses_command", lambda: False)
    assert names_of(run_search(spec(folder, content={**default_state()["content"], "text": "aguja"}))) == FOUND


@pytest.mark.skipif(not file_search.uses_command(), reason="con find solo en Linux y macOS")
def test_find_lets_documents_through_and_says_the_program_checks_them(folder):
    command = build_command(spec(folder, content={**default_state()["content"], "text": "aguja"}))
    assert "*.docx" in command.argv and "grep" in command.argv
    assert "documentos" in describe_command(command)
    # Sin texto que buscar, ni rastro de los documentos.
    assert "*.docx" not in build_command(spec(folder, name={**default_state()["name"], "text": "carta"})).argv


def test_other_conditions_still_apply_to_documents(folder):
    state = spec(folder, content={**default_state()["content"], "text": "aguja"}, name={**default_state()["name"], "text": "*.xlsx"})
    assert names_of(run_search(state)) == ["tabla.xlsx"]
    state = spec(folder, content={**default_state()["content"], "text": "aguja", "case": True})
    assert names_of(run_search(state)) == ["carta.docx", "plano.txt", "tabla.xlsx"]  # en el PDF está en mayúsculas


def rule(field, value, negate=False, join="and"):
    return {"field": field, "value": value, "negate": negate, "join": join}


def test_rules_with_documents_including_does_not_contain(folder):
    text = {**default_state()["content"], "text": "aguja"}
    found = run_search(spec(folder, advanced=True, clauses=[rule("content", text)]))
    assert names_of(found) == FOUND
    found = run_search(spec(folder, advanced=True, clauses=[rule("kind", {"kind": "files"}), rule("content", text, negate=True)]))
    assert names_of(found) == ["falso.docx", "nota.odt", "otro.txt"]


def test_documents_inside_archives(folder):
    buffer = io.BytesIO()
    docx(buffer, "Dentro del zip hay una aguja")
    with zipfile.ZipFile(folder / "paquete.zip", "w") as handle:
        handle.writestr("carpeta/dentro.docx", buffer.getvalue())
    found = run_search(spec(folder, content={**default_state()["content"], "text": "dentro del zip"}, archives=True))
    assert names_of(found) == ["dentro.docx"]


def test_a_saved_search_without_the_option_gets_it_on():
    assert file_search.merged_state({"archives": True})["documents"] is True
    assert file_search.merged_state({"documents": False})["documents"] is False


# ---------------------------------------------------------------- en un servidor, con su `find` y su `grep`
gnu_find = pytest.mark.skipif(sys.platform == "win32" or not file_search.find_reports_folders(), reason="hace falta el find de GNU")


@gnu_find
def test_on_a_server_documents_are_downloaded_only_with_permission(folder, tmp_path, monkeypatch):
    from tests.test_remote_search import ShellConnection, server_spec
    from directory_commander_tux_tux.core import listing, remote

    opened = []

    class Chunky:  # como un canal que da menos de lo pedido: un documento hay que leerlo entero
        def __init__(self, path):
            self.handle = open(path, "rb")

        def read(self, size):
            return self.handle.read(min(size, 100))

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.handle.close()

    class LocalFiles:  # el SFTP de ese «servidor», que es este equipo: para leer los documentos
        def open(self, path, mode):
            opened.append(os.path.basename(path))
            return Chunky(path)

        def stat(self, path):
            return os.stat(path)

        def close(self):
            pass

    connection = ShellConnection(LocalFiles())
    monkeypatch.setattr(remote, "connection_for", lambda path: connection)
    monkeypatch.setattr(listing, "_remote_entries", {})
    root = remote.make_path(connection.server, str(folder))
    content = {**default_state()["content"], "text": "aguja"}
    found = run_search(server_spec(root, content=content))
    assert names_of(found) == ["plano.txt"]
    assert any("no se miró dentro de 5 documentos" in note for note in found.notes), found.notes  # todos, también el falso
    found = run_search(server_spec(root, content=content, remote_read=True))
    assert names_of(found) == FOUND
    assert any("se leyeron 5 archivos" in note for note in found.notes), found.notes  # solo los documentos: el resto, con grep
    # Sin documentos que mirar, ningún aviso.
    found = run_search(server_spec(root, content=content, name={**default_state()["name"], "text": "*.txt"}))
    assert names_of(found) == ["plano.txt"] and not found.notes

    # Con reglas: lo que no es un documento lo decide `grep` en el servidor y no se descarga; los documentos, sí, también con «no contiene».
    for read in (False, True):
        opened.clear()
        found = run_search(server_spec(root, advanced=True, clauses=[rule("content", content)], remote_read=read))
        assert names_of(found) == (FOUND if read else ["plano.txt"])
        found = run_search(server_spec(root, advanced=True, clauses=[rule("kind", {"kind": "files"}), rule("content", content, negate=True)],
                                       remote_read=read))
        assert names_of(found) == (["falso.docx", "nota.odt", "otro.txt"] if read else ["otro.txt"])
        assert not [name for name in opened if not document_text.is_document(name)], opened

from directory_commander_tux_tux.core import tab_settings
from directory_commander_tux_tux.core.tab_names import distinguishing_prefixes


def test_only_the_folder_where_two_paths_part_ways_is_added():
    assert distinguishing_prefixes([r"C:\Downloads", r"C:\Users\David\Downloads"]) == {r"C:\Users\David\Downloads": "David\\"}
    assert distinguishing_prefixes([r"C:\Users\David\Videos\Vacaciones 2024\Fotos", r"C:\Users\David\Videos\Boda Ana\Fotos"]) == {
        r"C:\Users\David\Videos\Vacaciones 2024\Fotos": "Vacaciones 2024\\", r"C:\Users\David\Videos\Boda Ana\Fotos": "Boda Ana\\"}
    # Si no es la carpeta de justo encima, lo igual de en medio se resume con «…».
    assert distinguishing_prefixes([r"D:\Proyectos\Cliente Norte\2024\Final\Videos", r"D:\Proyectos\Cliente Sur\2024\Final\Videos"]) == {
        r"D:\Proyectos\Cliente Norte\2024\Final\Videos": "Cliente Norte\…\\", r"D:\Proyectos\Cliente Sur\2024\Final\Videos": "Cliente Sur\…\\"}
    assert distinguishing_prefixes(["/home/ana/Descargas", "/mnt/disco/Descargas"]) == {"/home/ana/Descargas": "ana/", "/mnt/disco/Descargas": "disco/"}


def test_three_with_the_same_name_and_ones_that_do_not_clash():
    found = distinguishing_prefixes([r"D:\a\x\Fotos", r"D:\b\x\Fotos", r"D:\Fotos", r"D:\Videos"])
    assert found == {r"D:\a\x\Fotos": "a\…\\", r"D:\b\x\Fotos": "b\…\\"}  # la de la raíz y la que no coincide, sin nada
    assert distinguishing_prefixes([r"C:\Downloads", r"c:\downloads\\"]) == {}  # la misma carpeta abierta dos veces no cuenta
    assert distinguishing_prefixes([r"C:\a\Downloads", r"D:\b\Downloads"], group_key=lambda path: path[:2] + path[-9:]) == {}


def test_long_folder_names_are_cut_where_they_still_differ():
    found = distinguishing_prefixes([r"E:\R\Copia de seguridad completa del portátil viejo\Doc", r"E:\R\Copia de seguridad completa del equipo nuevo\Doc"])
    assert found == {r"E:\R\Copia de seguridad completa del portátil viejo\Doc": "Copia d…átil viejo\\",
                     r"E:\R\Copia de seguridad completa del equipo nuevo\Doc": "Copia d…uipo nuevo\\"}
    # Iguales por el principio y por el final: el recorte va donde se diferencian.
    found = distinguishing_prefixes([r"E:\R\Copia de seguridad 2023 del portátil\Doc", r"E:\R\Copia de seguridad 2024 del portátil\Doc"])
    first, second = found.values()
    assert first != second and "2023" in first and "2024" in second and all(len(part) <= 21 for part in (first, second))


def test_it_is_on_unless_turned_off():
    assert tab_settings.normalize(None)["distinguish_same_names"] is True
    assert tab_settings.normalize({"distinguish_same_names": False})["distinguish_same_names"] is False

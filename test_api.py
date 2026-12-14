"""Checagem da validação da API: python test_api.py"""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "api"))
from index import Invalido, repetir, sem_repetidos, validar  # noqa: E402

ida = (date.today() + timedelta(days=60)).isoformat()
volta = (date.today() + timedelta(days=75)).isoformat()
OK = {"origem": "gru", "destino": "LIS", "ida": ida, "volta": volta, "adultos": "2"}


def recusa(**troca: str) -> None:
    try:
        validar({**OK, **troca})
    except Invalido:
        return
    raise AssertionError(f"deveria recusar {troca}")


assert validar(OK)["origem"] == "GRU"
assert validar({"origem": "GRU", "destino": "LIS", "de": ida, "ate": volta})["min"] == 15
recusa(origem="XXXX")
recusa(destino="GRU")
recusa(adultos="0")
recusa(adultos="9", criancas="1")
recusa(bebes="3")
recusa(volta=ida)
recusa(ida="2001-01-01")
recusa(classe="luxo")
voo = {"sai": "a", "chega": "b", "de": "GRU", "para": "LIS"}
dupla = [{"preco": p, "trechos": [{"voos": [voo]}]} for p in (1, 2)]
assert [o["preco"] for o in sem_repetidos(dupla)] == [1]
falhas = iter([RuntimeError("x"), [1]])
def instavel():
    r = next(falhas)
    if isinstance(r, Exception):
        raise r
    return r
assert repetir(instavel) == [1]
from datetime import date, timedelta
amanha = (date.today() + timedelta(days=1)).isoformat()
assert validar({"origem": "GRU", "ida": amanha, "noites": "14"}, explorar=True)["noites"] == 14
try:
    validar({"origem": "GRU", "ida": amanha, "noites": "30"}, explorar=True)
    raise AssertionError("noites acima do teto passou")
except Invalido:
    pass
class Limite(Exception):
    status_code = 429
chamadas = []
def bloqueada():
    chamadas.append(1)
    raise Limite()
try:
    repetir(bloqueada)
    raise AssertionError("429 passou")
except Limite:
    assert len(chamadas) == 1, "429 não pode repetir"
print("ok")

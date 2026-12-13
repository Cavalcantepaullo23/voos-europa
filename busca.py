"""Coleta preços ida+volta (Google Flights via lib `flights`/fli) e atualiza o painel.

Uso: python busca.py  (GRU e CNF, saídas em setembro/2027, 15 dias)
     python busca.py --origens GRU --destinos LIS,MAD --de 2027-09-01 --ate 2027-09-30 --dias 15
Grava historico.csv (calendário), conferido.csv (busca voo a voo) e dados.js (painel.html).
ponytail: 1 passageiro; bagagem despachada não entra no preço.
"""

import argparse
import csv
import json
import time
from datetime import date
from pathlib import Path

from fli.core import build_date_search_segments, build_flight_segments, resolve_airport
from fli.models import DateSearchFilters, FlightSearchFilters, PassengerInfo, SortBy
from fli.search import SearchDates, SearchFlights

AQUI = Path(__file__).parent
HIST = AQUI / "historico.csv"
CONF = AQUI / "conferido.csv"
BR = {"currency": "BRL", "language": "pt-BR", "country": "BR"}


def tentar(rotulo: str, buscar) -> list:
    """Google devolve vazio de forma intermitente: repete com espera crescente."""
    for tentativa in range(4):
        try:
            res = buscar() or []
            if res:
                return res
        except Exception as e:
            print(f"{rotulo}: ERRO {type(e).__name__}: {str(e)[:120]}")
        time.sleep(5 * (tentativa + 1))
    return []


def calendario(o: str, d: str, de: str, ate: str, dias: int) -> list:
    segs, tipo = build_date_search_segments(
        origin=resolve_airport(o), destination=resolve_airport(d),
        start_date=de, trip_duration=dias, is_round_trip=True,
    )
    f = DateSearchFilters(
        trip_type=tipo, passenger_info=PassengerInfo(adults=1), flight_segments=segs,
        from_date=de, to_date=ate, duration=dias,
    )
    return tentar(f"{o}-{d}", lambda: SearchDates().search(f, **BR))


def conferir(o: str, d: str, ida: str, volta: str) -> tuple | None:
    """Preço real da data mais barata: (preço, companhias, conexões)."""
    segs, tipo = build_flight_segments(
        origin=resolve_airport(o), destination=resolve_airport(d),
        departure_date=ida, return_date=volta,
    )
    f = FlightSearchFilters(
        trip_type=tipo, passenger_info=PassengerInfo(adults=1), flight_segments=segs,
        sort_by=SortBy.CHEAPEST, show_all_results=True,
    )
    pares = tentar(
        f"{o}-{d} conferir",
        lambda: [p for p in SearchFlights().search(f, **BR) or [] if p[1].price],
    )
    if not pares:
        return None
    ida_voo, volta_voo = min(pares, key=lambda p: p[1].price)
    pernas = [*ida_voo.legs, *volta_voo.legs]
    cias = sorted({p.airline.name.lstrip("_") for p in pernas})
    via = sorted({p.arrival_airport.name for p in pernas} - {o, d})
    return volta_voo.price, "+".join(cias), "+".join(via) or "direto"


def anexar(arquivo: Path, cabecalho: list, linhas: list) -> None:
    novo = not arquivo.exists()
    with arquivo.open("a", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        if novo:
            w.writerow(cabecalho)
        w.writerows(linhas)


def ler(arquivo: Path) -> list:
    if not arquivo.exists():
        return []
    with arquivo.open(encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def unicos(linhas: list) -> list:
    """Rodadas repetidas no mesmo dia: a última vence."""
    chave = ("coletado", "origem", "destino", "ida", "volta")
    return list({tuple(r[k] for k in chave): r for r in linhas}.values())


def publicar() -> None:
    dados = json.dumps({"hist": unicos(ler(HIST)), "conf": unicos(ler(CONF))}, separators=(",", ":"))
    (AQUI / "dados.js").write_text(f"window.DADOS={dados};\n", encoding="utf-8")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--origens", default="GRU,CNF")
    p.add_argument("--destinos", default="LIS,OPO,MAD,BCN,CDG,FCO,MXP,AMS,FRA,LHR")
    p.add_argument("--de", default="2027-09-01")
    p.add_argument("--ate", default="2027-09-30")
    p.add_argument("--dias", type=int, default=15)
    a = p.parse_args()

    hoje = date.today().isoformat()
    coletadas = 0
    for o in a.origens.split(","):
        for d in a.destinos.split(","):
            res = calendario(o, d, a.de, a.ate, a.dias)
            if not res:
                print(f"{o}-{d}: sem preço")
                continue
            anexar(HIST, ["coletado", "origem", "destino", "ida", "volta", "preco", "moeda"], [
                (hoje, o, d, r.date[0].date().isoformat(), r.date[1].date().isoformat(), r.price, r.currency)
                for r in res
            ])
            coletadas += 1
            m = min(res, key=lambda r: r.price)
            ida, volta = m.date[0].date().isoformat(), m.date[1].date().isoformat()
            real = conferir(o, d, ida, volta)
            if real:
                anexar(CONF, ["coletado", "origem", "destino", "ida", "volta", "preco", "cias", "via"],
                       [(hoje, o, d, ida, volta, *real)])
            print(f"{o}-{d}: calendário {m.price:.0f} | conferido {real[0] if real else '-'} ({len(res)} datas)")
            publicar()
            time.sleep(2)
    if not coletadas:  # falha visível: o GitHub avisa por e-mail
        raise SystemExit("nenhuma rota retornou preço")
    publicar()


if __name__ == "__main__":
    main()

"""API de busca ao vivo (Google Flights via `flights`/fli).

Local: python api/index.py  ->  http://127.0.0.1:8780
A classe `handler` também é o formato de função Python da Vercel.
ponytail: cache em memória por processo; sem limite de uso, adicionar antes de abrir ao público.
"""

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fli.core import build_date_search_segments, build_flight_segments, resolve_airport
from fli.models import (DateSearchFilters, ExploreRegion, ExploreSearchFilters, FlightSearchFilters,
                        PassengerInfo, SeatType, SortBy, TripType)
from fli.search import SearchDates, SearchFlights
from fli.search.explore import SearchExplore

RAIZ = Path(__file__).resolve().parent.parent
BR = {"currency": "BRL", "language": "pt-BR", "country": "BR"}
CLASSES = {"economica": SeatType.ECONOMY, "premium": SeatType.PREMIUM_ECONOMY,
           "executiva": SeatType.BUSINESS, "primeira": SeatType.FIRST}
CACHE: dict = {}
VALIDADE = 900  # segundos


class Invalido(ValueError):
    pass


def validar(q: dict, explorar: bool = False) -> dict:
    """Converte e limita os parâmetros que vêm da URL."""
    def inteiro(nome: str, padrao: int, minimo: int, maximo: int) -> int:
        try:
            v = int(q.get(nome, padrao))
        except ValueError:
            raise Invalido(f"{nome} precisa ser um número") from None
        if not minimo <= v <= maximo:
            raise Invalido(f"{nome} vai de {minimo} a {maximo}")
        return v

    def dia(nome: str) -> date:
        try:
            d = date.fromisoformat(q.get(nome, ""))
        except ValueError:
            raise Invalido(f"{nome} precisa ser uma data") from None
        if not date.today() <= d <= date.today() + timedelta(days=355):
            raise Invalido(f"{nome} precisa estar entre hoje e os próximos 11 meses")
        return d

    origem, destino = q.get("origem", "").upper(), q.get("destino", "").upper()
    for codigo in (origem,) if explorar else (origem, destino):
        if not re.fullmatch(r"[A-Z]{3}", codigo):
            raise Invalido("Use códigos de aeroporto de 3 letras, como GRU")
        try:
            resolve_airport(codigo)
        except Exception:
            raise Invalido(f"Aeroporto desconhecido: {codigo}") from None
    if origem == destino:
        raise Invalido("Origem e destino são iguais")
    p = {"origem": origem, "destino": "" if explorar else destino,
         "adultos": inteiro("adultos", 1, 1, 9), "criancas": inteiro("criancas", 0, 0, 8),
         "bebes": inteiro("bebes", 0, 0, 4), "classe": q.get("classe", "economica")}
    if p["classe"] not in CLASSES:
        raise Invalido("Classe desconhecida")
    if p["adultos"] + p["criancas"] + p["bebes"] > 9:
        raise Invalido("Máximo de 9 pessoas por busca")
    if p["bebes"] > p["adultos"]:
        raise Invalido("Cada bebê de colo precisa de um adulto")
    if explorar:
        p["ida"] = dia("ida")
        p["noites"] = inteiro("noites", 14, 1, 23)  # teto do Explore do Google
        if p["ida"] + timedelta(days=p["noites"]) > date.today() + timedelta(days=355):
            raise Invalido("A volta passa dos próximos 11 meses")
    elif "ida" in q:
        p["ida"], p["volta"] = dia("ida"), dia("volta")
        if p["volta"] <= p["ida"]:
            raise Invalido("A volta precisa ser depois da ida")
    else:
        p["de"], p["ate"] = dia("de"), dia("ate")
        if not 0 <= (p["ate"] - p["de"]).days <= 61:
            raise Invalido("A janela de ida vai até 60 dias")
        p["min"], p["max"] = inteiro("min", 15, 1, 60), inteiro("max", 15, 1, 60)
        if not 0 <= p["max"] - p["min"] <= 7:
            raise Invalido("A duração pode variar até 7 dias")
    return p


def pessoas(p: dict, so_adultos: bool = False) -> PassengerInfo:
    if so_adultos:
        return PassengerInfo(adults=p["adultos"] + p["criancas"])
    return PassengerInfo(adults=p["adultos"], children=p["criancas"], infants_on_lap=p["bebes"])


def bloqueado(e: Exception) -> bool:
    return getattr(e, "status_code", None) == 429 or "ds:1 payload" in str(e)  # 429 ou recusa sem dados


def repetir(buscar, vezes: int = 3) -> list:
    """O Google devolve vazio ou erro de forma intermitente."""
    erro = None
    for tentativa in range(vezes):
        try:
            res = buscar() or []
        except Exception as e:
            if bloqueado(e):  # repetir só prolonga o bloqueio
                raise
            erro, res = e, []
        else:
            erro = None
        if res:
            return res
        time.sleep(1 + tentativa)
    if erro:
        raise erro
    return []


def calendario(p: dict) -> dict:
    def uma(noites: int) -> list:
        segs, tipo = build_date_search_segments(
            origin=resolve_airport(p["origem"]), destination=resolve_airport(p["destino"]),
            start_date=p["de"].isoformat(), trip_duration=noites, is_round_trip=True)

        def buscar(so_adultos: bool) -> list:
            f = DateSearchFilters(
                trip_type=tipo, passenger_info=pessoas(p, so_adultos), flight_segments=segs,
                seat_type=CLASSES[p["classe"]], duration=noites,
                from_date=p["de"].isoformat(), to_date=p["ate"].isoformat())
            return repetir(lambda: SearchDates().search(f, **BR), vezes=2)  # calendário vazio demora: 3 passa de 75s

        res, estimado = buscar(False), False
        if not res and (p["criancas"] or p["bebes"]):
            res, estimado = buscar(True), True
        return [{"ida": r.date[0].date().isoformat(), "volta": r.date[1].date().isoformat(),
                 "noites": noites, "preco": r.price, "estimado": estimado} for r in res]

    with ThreadPoolExecutor(4) as tp:
        partes = tp.map(uma, range(p["min"], p["max"] + 1))
    return {"datas": [d for parte in partes for d in parte]}


def trecho(voo) -> dict:
    return {
        "duracao": voo.duration,
        "paradas": voo.stops,
        "voos": [{
            "cia": leg.airline.name.lstrip("_"), "cia_nome": leg.airline.value,
            "numero": leg.flight_number,
            "de": leg.departure_airport.name, "para": leg.arrival_airport.name,
            "de_nome": leg.departure_airport_name, "para_nome": leg.arrival_airport_name,
            "sai": leg.departure_datetime.isoformat(), "chega": leg.arrival_datetime.isoformat(),
            "duracao": leg.duration, "aviao": leg.aircraft, "espaco": leg.legroom_short,
            "tomada": bool(leg.amenities and (leg.amenities.power or leg.amenities.usb_power)),
            "tela": bool(leg.amenities and leg.amenities.on_demand_video),
            "wifi": bool(leg.amenities and leg.amenities.wifi),
        } for leg in voo.legs],
        "escalas": [{"cidade": e.city or e.airport_name, "duracao": e.duration,
                     "noite": e.overnight, "troca_aeroporto": e.change_of_airport}
                    for e in voo.layovers or []],
    }


def sem_repetidos(ofertas: list) -> list:
    """O mesmo voo vem várias vezes com números de codeshare diferentes."""
    unicos: dict = {}
    for o in ofertas:
        chave = tuple((v["sai"], v["chega"], v["de"], v["para"]) for t in o["trechos"] for v in t["voos"])
        unicos.setdefault(chave, o)  # a lista chega ordenada: fica o mais barato
    return list(unicos.values())


def voos(p: dict) -> dict:
    segs, tipo = build_flight_segments(
        origin=resolve_airport(p["origem"]), destination=resolve_airport(p["destino"]),
        departure_date=p["ida"].isoformat(), return_date=p["volta"].isoformat())

    def buscar(so_adultos: bool):
        f = FlightSearchFilters(
            trip_type=tipo, passenger_info=pessoas(p, so_adultos), flight_segments=segs,
            seat_type=CLASSES[p["classe"]], sort_by=SortBy.CHEAPEST, show_all_results=True)
        cliente = SearchFlights()
        pares = repetir(lambda: cliente.search(f, top_n=8, **BR))
        return f, cliente, [par for par in pares if par[1].price]

    f, cliente, pares = buscar(False)
    estimado = False
    if not pares and (p["criancas"] or p["bebes"]):
        f, cliente, pares = buscar(True)
        estimado = True
    ofertas = []
    for ida, volta in pares:
        co2 = (ida.co2_emissions_g or 0) + (volta.co2_emissions_g or 0)
        ofertas.append({
            "preco": volta.price, "estimado": estimado,
            "trechos": [trecho(ida), trecho(volta)], "co2_kg": round(co2 / 1000),
            "link": cliente.build_flight_booking_url(
                (ida, volta), passenger_info=f.passenger_info,
                seat_type=CLASSES[p["classe"]], **BR),
        })
    return {"ofertas": sem_repetidos(sorted(ofertas, key=lambda o: o["preco"]))}


def explorar(p: dict) -> dict:
    """Uma origem, a Europa inteira: o menor preço de cada cidade para uma data."""
    volta = (p["ida"] + timedelta(days=p["noites"])).isoformat()

    def buscar(so_adultos: bool) -> list:
        f = ExploreSearchFilters(
            trip_type=TripType.ROUND_TRIP, origin=resolve_airport(p["origem"]),
            destination=ExploreRegion.EUROPE, departure_date=p["ida"].isoformat(),
            passenger_info=pessoas(p, so_adultos), seat_type=CLASSES[p["classe"]],
            trip_length_window=[4, 23, p["noites"], p["noites"]])
        return repetir(lambda: [d for d in SearchExplore().search(f, **BR).destinations if d.price])

    res, estimado = buscar(False), False
    if not res and (p["criancas"] or p["bebes"]):
        res, estimado = buscar(True), True
    return {"destinos": [{
        "cidade": d.name, "pais": d.country, "aeroporto": d.destination_airport, "preco": d.price,
        "cia": d.airline_name, "paradas": d.stops, "duracao": d.duration_minutes,
        "ida": p["ida"].isoformat(), "volta": volta, "estimado": estimado,
    } for d in res]}


ROTAS = {"/api/calendario": calendario, "/api/voos": voos, "/api/explorar": explorar}
ESTATICOS = {"/": "explorar.html", "/explorar.html": "explorar.html", "/buscar.html": "buscar.html"}


class handler(BaseHTTPRequestHandler):
    def responder(self, status: int, corpo: bytes, tipo: str = "application/json", cache: int = 0) -> None:
        self.send_response(status)
        if cache:  # a CDN da Vercel repete a resposta sem chamar a função
            self.send_header("Cache-Control", f"public, s-maxage={cache}")
        self.send_header("Content-Type", f"{tipo}; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(corpo)

    def json(self, status: int, dados: dict, cache: int = 0) -> None:
        self.responder(status, json.dumps(dados, ensure_ascii=False).encode(), cache=cache)

    def do_GET(self) -> None:
        url = urlparse(self.path)
        if url.path in ESTATICOS:
            return self.responder(200, (RAIZ / ESTATICOS[url.path]).read_bytes(), "text/html")
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        # na Vercel o rewrite troca o caminho por /api/index: a rota vem em ?rota=
        caminho = f"/api/{q.pop('rota')}" if "rota" in q else url.path
        rota = ROTAS.get(caminho)
        if not rota:
            return self.json(404, {"erro": "Não encontrado"})
        try:
            p = validar(q, explorar=caminho == "/api/explorar")
            chave = (caminho, tuple(sorted(p.items())))
            quando, dados = CACHE.get(chave, (0, None))
            if time.time() - quando > VALIDADE:
                dados = rota(p)
                if any(dados.values()):
                    CACHE[chave] = (time.time(), dados)
            self.json(200, dados, cache=VALIDADE if any(dados.values()) else 0)
        except Invalido as e:
            self.json(400, {"erro": str(e)})
        except Exception as e:  # detalhe fica no log, não vai para o navegador
            print(f"{url.path}: {type(e).__name__}: {e}", file=sys.stderr)
            if bloqueado(e):
                return self.json(429, {"erro": "O Google Flights bloqueou o servidor por excesso de buscas. Espere alguns minutos."})
            self.json(502, {"erro": "O Google Flights não respondeu. Tente de novo em instantes."})


if __name__ == "__main__":
    porta = int(sys.argv[1]) if len(sys.argv) > 1 else 8780
    print(f"http://127.0.0.1:{porta}")
    ThreadingHTTPServer(("127.0.0.1", porta), handler).serve_forever()

"""Jogadores que, em princípio, não jogam: para a previsão de 1GV das 08:00, antes de haver onzes.

- Premier League: lista de lesionados, castigados e transferidos do Fantasy Premier League (a informação dos clubes).
- Outras ligas: a ESPN não publica lesões. Usa-se quem foi expulso no último jogo da liga e quem não esteve em nenhuma das
  últimas CONVOCATORIAS convocatórias. É uma indicação: não apanha castigos por amarelos nem lesões desta semana.
Sem dados, ninguém é retirado. O onze oficial (onzes_1gv.py) é que decide."""
import re

import pandas as pd

import marcador as mk

URL_FPL = "https://fantasy.premierleague.com/api/bootstrap-static/"
NOMES_FPL = {"Man Utd": "Manchester United", "Man City": "Manchester City", "Spurs": "Tottenham Hotspur",
             "Nott'm Forest": "Nottingham Forest", "Wolves": "Wolverhampton Wanderers"}
CONVOCATORIAS = 2
HIPOTESE_MINIMA = 50        # % de hipótese de jogar (Fantasy): abaixo disto sai da previsão; daqui para cima fica como dúvida
_CACHE = {}


def _palavras(nome):
    return set(re.findall(r"\w+", mk.unicodedata.normalize("NFKD", str(nome).replace("ø", "o").replace("Ø", "O").replace("ł", "l"))
                          .encode("ascii", "ignore").decode().lower()))


def _mesmo(espn, fpl):
    """O jogador da ESPN é o do Fantasy? O nome da ESPN tem de caber no nome completo, ou ter o nome da camisola todo e o 1.º nome."""
    e, completo, curto = _palavras(espn), _palavras(f"{fpl['first_name']} {fpl['second_name']}"), _palavras(fpl["web_name"])
    if not e:
        return False
    return e <= completo or (len(e & completo) >= 2) or e == curto


def _motivo_fpl(x):
    n = x.get("news") or ""
    if x["status"] == "s" or "uspended" in n:
        return "castigado"
    if x["status"] in ("u", "n"):
        return "não disponível"
    m = re.search(r"Expected back (\d+) (\w+)", n)
    meses = dict(zip("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), range(1, 13)))
    return "lesão" + (f", volta a {int(m[1]):02d}/{meses[m[2][:3]]:02d}" if m and m[2][:3] in meses else "")


def _fpl(equipa, jogadores):
    if "fpl" not in _CACHE:
        _CACHE["fpl"] = mk.get_json(URL_FPL, tentativas=2)
    js = _CACHE["fpl"]
    if not js:
        return None
    nota, eq = max((mk.parecenca(NOMES_FPL.get(t["name"], t["name"]), equipa), t["id"]) for t in js["teams"])
    if nota < 0.85:
        return None
    lista = [x for x in js["elements"] if x["team"] == eq]
    out = {}
    for j in jogadores:
        c = [x for x in lista if _mesmo(j["nome"], x)]
        if len(c) != 1 or c[0]["status"] == "a":          # sem ligação segura ou disponível
            continue
        h = c[0].get("chance_of_playing_next_round")
        if c[0]["status"] == "d" and h is not None and h >= HIPOTESE_MINIMA:
            out[j["id"]] = ("duvida", f"{h}% de hipótese de jogar")
        else:
            out[j["id"]] = ("fora", _motivo_fpl(c[0]))
    return out


def _ultimos_jogos(liga, equipa_id, antes):
    js = mk.get_json(f"{mk.ESPN.format(liga=liga)}/teams/{equipa_id}/schedule", tentativas=2) or {}
    L = []
    for ev in js.get("events", []):
        try:
            if ev["competitions"][0]["status"]["type"]["completed"] and pd.Timestamp(ev["date"]) < antes:
                L.append((pd.Timestamp(ev["date"]), str(ev["id"])))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return sorted(L, reverse=True)[:CONVOCATORIAS]


def _convocatorias(liga, equipa_id, jogadores, antes):
    from marcadores_hoje import onze
    jogos = _ultimos_jogos(liga, equipa_id, antes)
    if not jogos:
        return None
    out = {}
    dia, id_ = jogos[0]
    for ev in mk.jogos_espn(liga, dia):
        if ev["id"] == id_:
            for d in ev["golos"]:
                if d.get("redCard"):
                    out.update({str(a.get("id")): ("fora", "expulso no último jogo") for a in d.get("athletesInvolved") or []})
    listas = [onze(liga, i).get(str(equipa_id), {}) for _, i in jogos]
    if len(listas) == CONVOCATORIAS and all(len(l) >= 14 for l in listas):        # só com as convocatórias completas
        for j in jogadores:
            if not any(j["id"] in l for l in listas):
                out.setdefault(j["id"], ("fora", f"fora das últimas {CONVOCATORIAS} convocatórias"))
            elif j["id"] not in listas[0]:
                out.setdefault(j["id"], ("duvida", "fora da última convocatória"))
    return out


def ausentes(liga, equipa_id, equipa, jogadores, antes):
    """{id do jogador: ("fora" | "duvida", motivo)}. Nunca falha: sem dados devolve {}."""
    try:
        r = _fpl(equipa, jogadores) if liga == "eng.1" else None
        if r is None:
            r = _convocatorias(liga, equipa_id, jogadores, antes)
        return r or {}
    except Exception as ex:
        print(f"AVISO: não consegui ver as ausências de {equipa} ({type(ex).__name__}: {ex}).")
        return {}

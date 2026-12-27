"""Jogos por começar e respetivas odds (DraftKings) na ESPN, para os alertas de 2GV não dependerem de o football-data.co.uk
já ter atualizado o ficheiro de jogos."""
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from cartao_alertas import ESPN, LIGAS_ESPN, _get, _sim

FUSO = "Europe/London"          # a mesma hora do fixtures.csv (e de Lisboa)
MIN_PARECENCA = 0.6             # para ligar um jogo da ESPN ao mesmo jogo no site
MIN_PARECENCA_NOME = 0.75       # para dar a uma equipa da ESPN o nome que tem nos ficheiros do site


def _odds(comp):
    """(casa, empate, fora, linha de golos, mais, menos) do primeiro bloco de odds completo, ou None."""
    from marcadores_hoje import _odd_fecho
    for o in comp.get("odds") or []:
        if not o:
            continue
        ml, tot = o.get("moneyline") or {}, o.get("total") or {}
        h, a = _odd_fecho(ml.get("home"))[0], _odd_fecho(ml.get("away"))[0]
        d = _odd_fecho(ml.get("draw") or o.get("drawOdds"))[0]
        mais, linha = _odd_fecho(tot.get("over"))
        menos = _odd_fecho(tot.get("under"))[0]
        linha = linha or o.get("overUnder")
        if all((h, d, a, linha, mais, menos)):
            return h, d, a, float(linha), mais, menos
    return None


def jogos(codigos, hoje, dias_a_frente):
    """Jogos ainda por começar das competições pedidas, de hoje até hoje + dias_a_frente (hora de Lisboa)."""
    fim = hoje + pd.Timedelta(days=dias_a_frente)
    pedidos = [(c, d) for c in codigos for d in pd.date_range(hoje, fim + pd.Timedelta(days=1))]
    with ThreadPoolExecutor(8) as ex:
        respostas = list(ex.map(lambda p: _get(ESPN.format(liga=LIGAS_ESPN[p[0]], dia=f"{p[1]:%Y%m%d}")), pedidos))
    falhas = sum(r is None for r in respostas)
    if falhas:
        print(f"AVISO: {falhas} de {len(pedidos)} pedidos à ESPN falharam.")
    out, vistos = [], set()
    for (cod, _), js in zip(pedidos, respostas):
        for ev in (js or {}).get("events", []):
            try:
                quando = pd.Timestamp(ev["date"]).tz_convert(FUSO)
                dia = pd.Timestamp(quando.date())
                if ev["id"] in vistos or not hoje <= dia <= fim or ev["status"]["type"]["state"] != "pre":
                    continue
                vistos.add(ev["id"])
                comp = ev["competitions"][0]
                eq = {c["homeAway"]: c["team"] for c in comp["competitors"]}
                out.append({"Div": cod, "Date": dia, "Time": f"{quando:%H:%M}", "HomeTeam": eq["home"]["displayName"],
                            "AwayTeam": eq["away"]["displayName"], "odds_espn": _odds(comp)})
            except (KeyError, IndexError, TypeError, ValueError) as ex_:
                print(f"AVISO: jogo da ESPN ilegível em {cod} ({type(ex_).__name__})")
    return out


def juntar(fx, lista, tem_odds):
    """Junta os jogos da ESPN aos do site. O mesmo jogo não se repete: ficam os dados do site e, se este não tiver as odds
    do jogo (tem_odds(linha) falso), as da ESPN. Devolve a tabela com as colunas odds_espn e so_espn."""
    fx = fx.reset_index(drop=True)
    fx["odds_espn"], fx["so_espn"] = None, False
    novos = []
    for e in lista:
        mesmos = fx[(fx.Div == e["Div"]) & (fx.Date == e["Date"])]
        s = [(min(_sim(r.HomeTeam, e["HomeTeam"]), _sim(r.AwayTeam, e["AwayTeam"])), i) for i, r in mesmos.iterrows()]
        if s and max(s)[0] >= MIN_PARECENCA:
            i = max(s)[1]
            if not tem_odds(fx.loc[i]):
                fx.at[i, "odds_espn"] = e["odds_espn"]
        else:
            novos.append(dict(e, so_espn=True))
    return pd.concat([fx, pd.DataFrame(novos)], ignore_index=True) if novos else fx


def nome_no_site(nome, nomes):
    """O nome da equipa nos ficheiros do site, ou o da ESPN se nenhum for suficientemente parecido."""
    s = max(((_sim(n, nome), n) for n in nomes), default=(0, nome))
    return s[1] if s[0] >= MIN_PARECENCA_NOME else nome

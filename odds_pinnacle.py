#!/usr/bin/env python3
"""
Regista as odds da Pinnacle (The Odds API) dos jogos de hoje, ao lado das que o robô usou, para mais tarde comparar qual prevê melhor.
Não envia nada nem muda os alertas.

Cada campeonato com jogos por registar gasta 2 créditos (1X2 e golos), dos 500 por mês do plano grátis.
A chave vem da variável ODDS_API_KEY (segredo do GitHub) e nunca é escrita: o repositório e os registos das execuções são públicos.

Uso:
  python odds_pinnacle.py              # regista os jogos de hoje em odds_pinnacle.csv
  python odds_pinnacle.py --ligas      # confirma a chave e os campeonatos disponíveis (não gasta créditos)
  python odds_pinnacle.py --comparar   # compara as duas previsões nos jogos já terminados
"""
import argparse
import os
import sys
from datetime import datetime
from math import exp, factorial, log
from zoneinfo import ZoneInfo

import pandas as pd
import requests

from alertas_futebol import _probs_1x2
from analise_semanal import p_eventos
from marcador import ligar

PASTA = os.path.dirname(os.path.abspath(__file__))
FICHEIRO = os.path.join(PASTA, "odds_pinnacle.csv")
HISTORICO = os.path.join(PASTA, "historico_jogos.csv")
API = "https://api.the-odds-api.com/v4/sports"
FUSO = ZoneInfo("Europe/Lisbon")
CUSTO = 2                       # créditos por campeonato: 1X2 e golos
RESERVA = 8                     # créditos que ficam sempre por gastar
CHAVE = ["data_jogo", "casa", "fora"]
COLUNAS = CHAVE + ["hora", "liga", "odd_1", "odd_x", "odd_2", "linha", "mais", "menos", "pin_lam_c", "pin_lam_f", "robo_lam_c", "robo_lam_f",
                   "odds_de", "registado_em"]
LIGAS = {"E0": "soccer_epl", "SP1": "soccer_spain_la_liga", "D1": "soccer_germany_bundesliga", "D2": "soccer_germany_bundesliga2",
         "I1": "soccer_italy_serie_a", "F1": "soccer_france_ligue_one", "N1": "soccer_netherlands_eredivisie",
         "P1": "soccer_portugal_primeira_liga", "T1": "soccer_turkey_super_league",
         "CL": "soccer_uefa_champs_league", "EL": "soccer_uefa_europa_league", "ECL": "soccer_uefa_europa_conference_league"}


def pedir(caminho, **parametros):
    """(dados, créditos que restam). Os erros nunca mostram o endereço, que leva a chave."""
    chave = os.environ.get("ODDS_API_KEY", "").strip()
    if not chave:
        raise RuntimeError("falta o segredo ODDS_API_KEY")
    try:
        r = requests.get(API + caminho, params={"apiKey": chave, **parametros}, timeout=30)
    except requests.RequestException as ex:
        raise RuntimeError(f"sem ligação à The Odds API ({type(ex).__name__})") from None
    if r.status_code != 200:
        motivo = {401: "chave recusada ou créditos esgotados", 422: "pedido inválido", 429: "demasiados pedidos"}.get(r.status_code, "erro")
        raise RuntimeError(f"The Odds API respondeu {r.status_code}: {motivo}")
    resta = r.headers.get("x-requests-remaining")
    return r.json(), int(float(resta)) if resta else None


def lambdas(h, d, a, linha, mais, menos):
    """Golos esperados (casa, fora) implícitos nas odds, sem margem. Serve para qualquer linha de golos, incluindo 2,25 e 2,75."""
    justa = (1 / mais + 1 / menos) * mais                                  # odd justa de "mais"
    metades = [linha - 0.25, linha + 0.25] if linha * 2 % 1 else [linha]    # nas linhas de quarto, a aposta divide-se pelas duas ao lado

    def retorno(t):
        total = 0.0
        for n in range(25):
            total += exp(-t) * t ** n / factorial(n) * sum(justa if n > m else 1.0 if n == m else 0.0 for m in metades) / len(metades)
        return total
    lo, hi = 0.3, 9.0
    for _ in range(50):
        meio = (lo + hi) / 2
        lo, hi = (meio, hi) if retorno(meio) < 1 else (lo, meio)
    t, dif = (lo + hi) / 2, (1 / h - 1 / a) / (1 / h + 1 / d + 1 / a)
    lo, hi = 0.02, 0.98
    for _ in range(40):
        s = (lo + hi) / 2
        ph, _, pa = _probs_1x2(t * s, t * (1 - s))
        lo, hi = (s, hi) if ph - pa < dif else (lo, s)
    return t * s, t * (1 - s)


def odds_do_evento(ev):
    """(1, X, 2, linha, mais, menos, hora das odds) da Pinnacle, ou None se faltar alguma."""
    for casa in ev.get("bookmakers", []):
        if casa["key"] != "pinnacle":
            continue
        m = {x["key"]: x for x in casa["markets"]}
        if "h2h" not in m or "totals" not in m:
            return None
        r = {o["name"]: o["price"] for o in m["h2h"]["outcomes"]}
        g = {o["name"]: o for o in m["totals"]["outcomes"]}
        try:
            v = (r[ev["home_team"]], r["Draw"], r[ev["away_team"]], g["Over"]["point"], g["Over"]["price"], g["Under"]["price"])
        except KeyError:
            return None
        return (*v, m["h2h"].get("last_update", "")) if min(v[:3] + v[4:]) > 1 else None
    return None


def ler():
    return pd.read_csv(FICHEIRO, dtype=str, keep_default_na=False) if os.path.exists(FICHEIRO) else pd.DataFrame(columns=COLUNAS)


def registar(agora):
    H, R = pd.read_csv(HISTORICO, dtype=str, keep_default_na=False), ler()
    feitos = set(map(tuple, R[CHAVE].values))
    H = H[(H.data_jogo == f"{agora:%Y-%m-%d}") & H.liga.isin(LIGAS) & (H.hora > f"{agora:%H:%M}") & (H.m_lam_c != "")]
    H = H[[tuple(x) not in feitos for x in H[CHAVE].values]]
    if not len(H):
        print("Sem jogos por registar.")
        return
    novos, resta = [], pedir("/")[1]                 # a lista de campeonatos não gasta créditos e diz quantos restam
    for liga, jogos in H.groupby("liga"):
        if resta is not None and resta - CUSTO < RESERVA:
            print(f"AVISO: só restam {resta} créditos; os outros campeonatos ficam por registar.")
            break
        try:
            dados, resta = pedir(f"/{LIGAS[liga]}/odds", bookmakers="pinnacle", markets="h2h,totals", oddsFormat="decimal")
        except RuntimeError as ex:
            print(f"AVISO: {liga}: {ex}")
            continue
        eventos = [{"casa": e["home_team"], "casa_curto": e["home_team"], "fora": e["away_team"], "fora_curto": e["away_team"], "ev": e} for e in dados
                   if pd.Timestamp(e["commence_time"]).tz_convert(FUSO).date() == agora.date()]
        for j in jogos.itertuples():
            ev = ligar(j.casa, j.fora, eventos)
            o = ev and odds_do_evento(ev["ev"])
            if not o:
                print(f"{liga} {j.casa}–{j.fora}: {'sem odds da Pinnacle' if ev else 'jogo não encontrado'}")
                continue
            lc, lf = lambdas(*o[:6])
            novos.append([j.data_jogo, j.casa, j.fora, j.hora, liga, *o[:6], round(lc, 3), round(lf, 3), j.m_lam_c, j.m_lam_f, o[6], f"{agora:%Y-%m-%d %H:%M}"])
            print(f"{liga} {j.casa}–{j.fora} ({ev['casa']}–{ev['fora']}): 2GV Pinnacle {p_eventos(lc, lf)[1]:.1%} · robô {p_eventos(float(j.m_lam_c), float(j.m_lam_f))[1]:.1%}")
    if novos:
        pd.concat([R, pd.DataFrame(novos, columns=COLUNAS).astype(str)], ignore_index=True).to_csv(FICHEIRO, index=False, encoding="utf-8")
    print(f"{len(novos)} jogo(s) registado(s) de {len(H)} · créditos que restam: {resta}")


def comparar():
    """Nos mesmos jogos terminados, o erro médio (quanto menor, melhor) de cada previsão no 1X2 e no mais/menos 2,5, e os 2GV esperados."""
    H = pd.read_csv(HISTORICO, dtype=str, keep_default_na=False)
    m = ler().merge(H[CHAVE + ["resultado", "gv_ocorreu"]], on=CHAVE)
    m = m[m.resultado.str.fullmatch(r"\d+-\d+")]
    if not len(m):
        print("Ainda não há jogos terminados para comparar.")
        return
    print(f"{len(m)} jogos terminados")
    for nome, c in (("Pinnacle", "pin"), ("Robô", "robo")):
        e1 = eg = esperados = 0.0
        for r in m.itertuples():
            lc, lf = float(getattr(r, c + "_lam_c")), float(getattr(r, c + "_lam_f"))
            g, s = map(int, r.resultado.split("-"))
            e1 -= log(_probs_1x2(lc, lf)[0 if g > s else 1 if g == s else 2])
            menos = sum(exp(-lc - lf) * (lc + lf) ** k / factorial(k) for k in range(3))
            eg -= log(menos if g + s < 3 else 1 - menos)
            esperados += p_eventos(lc, lf)[1]
        print(f"{nome}: erro no 1X2 {e1 / len(m):.4f} · nos golos {eg / len(m):.4f} · 2GV esperados {esperados:.1f}")
    print(f"2GV que aconteceram: {(m.gv_ocorreu == 'S').sum()} (em {m.gv_ocorreu.isin(['S', 'N']).sum()} jogos já verificados)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ligas", action="store_true")
    ap.add_argument("--comparar", action="store_true")
    a = ap.parse_args()
    if a.comparar:
        return comparar()
    try:
        if a.ligas:
            dados, resta = pedir("/", all="true")
            ha = {x["key"] for x in dados}
            print("Chave aceite · créditos que restam:", resta, "· em falta:", [k for k in LIGAS.values() if k not in ha] or "nenhum campeonato")
        else:
            registar(datetime.now(FUSO))
    except RuntimeError as ex:
        sys.exit(f"ERRO: {ex}")


if __name__ == "__main__":
    main()

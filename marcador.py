#!/usr/bin/env python3
"""
Alertas de PRIMEIRO MARCADOR para jogadores de quem a equipa depende para marcar.

Para cada jogo de hoje e amanhã (Premier League, La Liga, Bundesliga, Serie A, Ligue 1, Liga Portugal e
Eredivisie):
  1. golos esperados de cada equipa a partir das odds (1X2 e mais/menos 2,5) do fixtures.csv do football-data.co.uk
     (a mesma função do bot dos alertas);
  2. quota de cada jogador nos golos da equipa, com os dados da época na ESPN: metade golos, metade remates à
     baliza (os remates à baliza dependem menos da sorte do que os golos), por jogo em que joga;
  3. P(jogador marca o 1.º golo) = P(há golos) x P(a equipa dele marca primeiro) x quota do jogador
     e a odd justa = 1 / P.
Envia para o Telegram os jogadores com quota alta e regista tudo em registo_marcador.csv. Nos dias seguintes vai
buscar à ESPN quem marcou o primeiro golo e marca se acertou, para se avaliar a estratégia.

A coluna odd_casa do registo fica vazia: preenche-a (no GitHub, editando o CSV) com a odd que a tua casa de apostas
dava, para o resumo calcular o lucro/prejuízo das apostas que cumpriam a regra (odd da casa >= odd mínima).

Uso:
  python marcador.py                 # analisa e envia para o Telegram
  python marcador.py --sem-telegram  # só mostra no ecrã
  python marcador.py --diagnostico   # mostra como os nomes das equipas foram ligados entre os dois sites
"""
import argparse
import os
import time
import unicodedata
from datetime import datetime, timezone
from difflib import SequenceMatcher
from math import exp

import pandas as pd
import requests

from alertas_futebol import URL_FIXTURES, enviar_telegram, lambdas_mercado, ler_csv

# ============================ CONFIGURAÇÃO ============================
LIGAS_MARCADOR = {   # código football-data.co.uk -> (código ESPN, nome)
    "E0": ("eng.1", "Premier League"), "SP1": ("esp.1", "La Liga"), "D1": ("ger.1", "Bundesliga"),
    "I1": ("ita.1", "Serie A"), "F1": ("fra.1", "Ligue 1"), "P1": ("por.1", "Liga Portugal"),
    "N1": ("ned.1", "Eredivisie"),
}
# Taças que não estão no fixtures.csv: código -> (competição na ESPN, campeonato de onde vêm os números dos jogadores, nome).
# Só entram os jogos indicados em jogos_1gv.csv com este código e com as odds 1X2.
TACAS = {"ITSC": ("ita.super_cup", "ita.1", "Supertaça de Itália"), "KSA": ("ksa.1", "ksa.1", "Liga da Arábia Saudita")}
DIAS_A_FRENTE = 1          # 0 = só hoje; 1 = hoje e amanhã
PESO_GOLOS = 0.5           # quota do jogador: 50% golos + 50% remates à baliza
MIN_QUOTA = 0.32           # ⭐: só jogadores com pelo menos 32% dos golos/remates da equipa (1 em cada 9 escolhidos; antes 40%, com a conta antiga)
MIN_PROB = 0.0             # probabilidade mínima de marcar o 1.º golo do jogo (0 = desligado, para incluir
                           # jogadores de equipas que não são favoritas)
MIN_JOGOS_JOGADOR = 4      # jogos do jogador (titular = 1, suplente = 0,35); só enquanto não há onze oficial
# Quem jogou pouco tem números pouco fiáveis (1 golo em 2 jogos parece muito). Por isso, à quota de cada jogador juntam-se JOGOS_NORMAL
# jogos com a parte normal dos golos da equipa para um titular da sua posição.
# Teste de 29/12/2026 (4662 jogos de 2025 e 2026, 7 campeonatos, só com o que se sabia antes de cada jogo): quando a equipa abriu o
# marcador, foi o escolhido entre os titulares em 27,4% das vezes, contra 25,2% com a conta antiga (esta época: 30,3% contra 27,5%).
JOGOS_NORMAL = 8
QUOTA_POSICAO = {"G": 0.0, "D": 0.037, "M": 0.086, "F": 0.204}         # posição geral do jogador (plantel da ESPN)
QUOTA_POSICAO_ONZE = {"G": 0.0, "D": 0.031, "M": 0.093, "F": 0.228}    # posição em que joga neste onze
MIN_GOLOS_EQUIPA = 6       # equipas com menos golos na época ainda não têm dados suficientes
QUOTA_MAXIMA = 0.65        # limite (protege contra jogadores com poucos jogos e muitos golos)
MARGEM_VALOR = 1.10        # odd mínima para apostar = odd justa x 1,10 (10% de folga para os erros do modelo)
# Em cada jogo com um jogador que cumpra os critérios, o alerta mostra também o melhor jogador da outra equipa
# (mesmo que esse não cumpra), para comparares os dois lados.
# =====================================================================

ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{liga}"
PASTA = os.path.dirname(os.path.abspath(__file__))
FICHEIRO_REGISTO = os.path.join(PASTA, "registo_marcador.csv")
FICHEIRO_1GV = os.path.join(PASTA, "jogos_1gv.csv")
FICHEIRO_ENVIADOS = os.path.join(PASTA, "onzes_enviados.csv")      # escrito pelo onzes_1gv.py
FICHEIRO_PREVISAO = os.path.join(PASTA, "previsao_enviada.csv")    # escrito pelo previsao_1gv.py
FICHEIRO_JOGOS_1GV = os.path.join(PASTA, "jogos_1gv.csv")
COLUNAS_REGISTO = ["data_jogo", "hora", "liga", "casa", "fora", "evento_espn", "jogador", "id_jogador", "equipa",
                   "quota", "golos_jogador", "remates_baliza_jogador", "lam_equipa", "lam_adversario",
                   "p_primeiro", "odd_justa", "odd_minima", "odd_casa", "primeiro_marcador", "acertou", "registado_em",
                   "cumpre", "marcou"]
CABECALHOS = {"User-Agent": "Mozilla/5.0 (alertas-futebol; uso pessoal)"}

# nomes do football-data.co.uk (normalizados) -> nome da ESPN (normalizado); só os que a comparação automática falha
ALIAS = {
    "man city": "manchester city", "man united": "manchester united", "nott m forest": "nottingham forest",
    "wolves": "wolverhampton wanderers", "spurs": "tottenham hotspur", "sheffield united": "sheffield united",
    "ath madrid": "atletico madrid", "ath bilbao": "athletic club", "sociedad": "real sociedad",
    "vallecano": "rayo vallecano", "betis": "real betis", "celta": "celta vigo", "espanol": "espanyol",
    "santander": "racing santander", "ein frankfurt": "eintracht frankfurt", "m gladbach": "borussia monchengladbach",
    "dortmund": "borussia dortmund", "leverkusen": "bayer leverkusen", "fc koln": "koln", "hertha": "hertha berlin",
    "paris sg": "paris saint germain", "st etienne": "saint etienne", "inter": "internazionale", "milan": "milan",
    "verona": "hellas verona", "sp lisbon": "sporting", "sp braga": "braga", "guimaraes": "vitoria guimaraes",
    "for sittard": "fortuna sittard", "nijmegen": "nec", "psv eindhoven": "psv", "az alkmaar": "az",
    "go ahead eagles": "go ahead eagles", "sparta rotterdam": "sparta rotterdam", "estrela": "estrela",
}
RUIDO = {"fc", "cf", "afc", "sc", "ac", "as", "ssc", "rc", "cd", "ud", "sv", "fk", "sk", "vfb", "vfl", "tsg", "fsv",
         "rcd", "sd", "ca", "club", "de", "us", "ogc", "aj", "1", "cp", "sad", "bc", "if", "bk", "calcio"}


# ------------------------------ ESPN ------------------------------
def get_json(url, tentativas=3):
    for i in range(1, tentativas + 1):
        try:
            r = requests.get(url, headers=CABECALHOS, timeout=30)
            if r.status_code == 200:
                return r.json()
            print(f"AVISO: HTTP {r.status_code} em {url} (tentativa {i}/{tentativas})")
        except (requests.RequestException, ValueError) as e:
            print(f"AVISO: {type(e).__name__} em {url} (tentativa {i}/{tentativas})")
        if i < tentativas:
            time.sleep(3 * i)
    return None


def jogos_espn(liga_espn, data):
    """Jogos da ESPN num dia: id, hora, equipas (id e nome), estado e lista de golos."""
    js = get_json(f"{ESPN.format(liga=liga_espn)}/scoreboard?dates={data:%Y%m%d}")
    out = []
    for ev in (js or {}).get("events", []):
        try:
            comp = ev["competitions"][0]
            eq = {c["homeAway"]: c for c in comp["competitors"]}
            out.append({"id": str(ev["id"]), "data": ev.get("date", ""),
                        "casa_id": str(eq["home"]["team"]["id"]), "casa": eq["home"]["team"].get("displayName", ""),
                        "fora_id": str(eq["away"]["team"]["id"]), "fora": eq["away"]["team"].get("displayName", ""),
                        "casa_curto": eq["home"]["team"].get("shortDisplayName", ""),
                        "fora_curto": eq["away"]["team"].get("shortDisplayName", ""),
                        "terminado": bool(ev.get("status", {}).get("type", {}).get("completed")),
                        "golos": comp.get("details", [])})
        except (KeyError, IndexError, TypeError):
            continue
    return out


def _stats(atleta):
    """Junta as estatísticas do atleta num dicionário {nome: valor}."""
    d = {}
    splits = (atleta.get("statistics") or {}).get("splits") or {}
    if isinstance(splits, list):
        splits = splits[0] if splits else {}
    for cat in splits.get("categories", []) or []:
        for s in cat.get("stats", []) or []:
            try:
                d[s["name"]] = float(s.get("value") or 0)
            except (KeyError, TypeError, ValueError):
                pass
    return d


_CACHE_PLANTEL = {}


def plantel(liga_espn, equipa_id):
    """Jogadores da equipa com jogos, golos e remates à baliza da época (ESPN)."""
    chave = (liga_espn, equipa_id)
    if chave in _CACHE_PLANTEL:
        return _CACHE_PLANTEL[chave]
    js = get_json(f"{ESPN.format(liga=liga_espn)}/teams/{equipa_id}/roster")
    jogadores = []
    for a in (js or {}).get("athletes", []):
        s = _stats(a)
        lesoes = a.get("injuries") or []
        estado_lesao = ""
        if lesoes:
            l0 = lesoes[0] if isinstance(lesoes, list) else {}
            estado_lesao = str(l0.get("status") or l0.get("type", {}).get("description") or "lesionado")
        jogadores.append({
            "id": str(a.get("id", "")), "nome": a.get("displayName") or a.get("fullName", "?"),
            "posicao": (a.get("position") or {}).get("abbreviation", ""),
            "jogos": s.get("appearances", 0.0), "suplente": s.get("subIns", 0.0),
            "golos": s.get("totalGoals", 0.0), "remates_baliza": s.get("shotsOnTarget", 0.0),
            "lesao": estado_lesao})
    _CACHE_PLANTEL[chave] = jogadores
    return jogadores


def zona(posicao):
    """Posição da ESPN no onze (CD-L, AM-R, CF, ...) -> G, D, M ou F."""
    p = str(posicao or "").upper()
    if p == "G":
        return "G"
    if p.startswith(("F", "CF", "LF", "RF", "ST", "RCF", "LCF")):
        return "F"
    return "M" if "M" in p or p in ("LW", "RW") else "D"


def quotas(jogadores, onze=None):
    """Parte dos golos/remates à baliza da equipa que é de cada jogador, por jogo em que joga, puxada para o normal da posição.
    onze: {id: posição} dos titulares, se já se souber; nesse caso só devolve esses."""
    if not jogadores:
        return []
    jogos_eq = max(j["jogos"] for j in jogadores) or 0
    golos_eq = sum(j["golos"] for j in jogadores)
    rb_eq = sum(j["remates_baliza"] for j in jogadores)
    if jogos_eq < 3 or golos_eq < MIN_GOLOS_EQUIPA or rb_eq <= 0:
        return []
    out = []
    for j in jogadores:
        titular = max(j["jogos"] - j["suplente"], 0)
        jogos_j = titular + 0.35 * j["suplente"]
        if j["id"] not in onze if onze is not None else jogos_j < MIN_JOGOS_JOGADOR:
            continue
        normal = QUOTA_POSICAO_ONZE[zona(onze[j["id"]])] if onze and onze[j["id"]] else QUOTA_POSICAO.get(j["posicao"], QUOTA_POSICAO["M"])
        q_g = (j["golos"] / (golos_eq / jogos_eq) + JOGOS_NORMAL * normal) / (jogos_j + JOGOS_NORMAL)
        q_r = (j["remates_baliza"] / (rb_eq / jogos_eq) + JOGOS_NORMAL * normal) / (jogos_j + JOGOS_NORMAL)
        q = min(PESO_GOLOS * q_g + (1 - PESO_GOLOS) * q_r, QUOTA_MAXIMA)
        out.append(dict(j, quota=q, golos_equipa=golos_eq, jogos_equipa=jogos_eq))
    return sorted(out, key=lambda x: -x["quota"])


# ------------------------- ligar os nomes -------------------------
def normalizar(nome):
    n = unicodedata.normalize("NFKD", str(nome)).encode("ascii", "ignore").decode().lower()
    n = "".join(ch if ch.isalnum() else " " for ch in n)
    n = " ".join(n.split())
    n = ALIAS.get(n, n)
    return " ".join(t for t in n.split() if t not in RUIDO) or n


def parecenca(a, b):
    a, b = normalizar(a), normalizar(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ta, tb = set(a.split()), set(b.split())
    tokens = len(ta & tb) / min(len(ta), len(tb))
    if a in b or b in a:
        tokens = max(tokens, 0.9)
    return max(tokens, SequenceMatcher(None, a, b).ratio())


def ligar(casa, fora, eventos):
    """Evento da ESPN que corresponde ao jogo do football-data (compara as duas equipas ao mesmo tempo)."""
    melhor, nota = None, 0.0
    for ev in eventos:
        sc = max(parecenca(casa, ev["casa"]), parecenca(casa, ev["casa_curto"]))
        sf = max(parecenca(fora, ev["fora"]), parecenca(fora, ev["fora_curto"]))
        if min(sc, sf) >= 0.5 and sc + sf > nota:
            melhor, nota = ev, sc + sf
    return melhor if nota >= 1.3 else None


# ------------------------------ cálculo ------------------------------
def prob_primeiro(lam_eq, lam_adv, quota):
    total = lam_eq + lam_adv
    if total <= 0:
        return 0.0
    return (1 - exp(-total)) * (lam_eq / total) * quota


def jogos_tacas(hoje, ate):
    """Jogos de taça indicados em jogos_1gv.csv, com os golos esperados tirados das odds 1X2 escritas no ficheiro."""
    if not os.path.exists(FICHEIRO_1GV):
        return []
    from marcadores_hoje import lambdas_odds       # aqui dentro: marcadores_hoje importa este módulo
    d = pd.read_csv(FICHEIRO_1GV, dtype=str).fillna("")
    out = []
    for r in d.itertuples():
        data = pd.to_datetime(r.data_jogo, errors="coerce")
        if r.liga not in TACAS or pd.isna(data) or not hoje <= data <= ate:
            continue
        odds = [pd.to_numeric(x.replace(",", "."), errors="coerce") for x in (r.odd_1, r.odd_x, r.odd_2)]
        lam = lambdas_odds(*odds) if all(o > 1 for o in odds) else None
        out.append(pd.Series({"Div": r.liga, "Date": data, "Time": r.hora, "HomeTeam": r.casa, "AwayTeam": r.fora, "lam": lam}))
    return out


def analisar_dia(hoje, diagnostico=False):
    ligas = LIGAS_MARCADOR
    fx = ler_csv(URL_FIXTURES)
    if fx is None:
        raise SystemExit("ERRO: não consegui descarregar o fixtures.csv")
    fx["Date"] = pd.to_datetime(fx["Date"], dayfirst=True, errors="coerce")
    ate = hoje + pd.Timedelta(days=DIAS_A_FRENTE)
    fx = fx[fx.Div.isin(ligas) & (fx.Date >= hoje) & (fx.Date <= ate)]
    candidatos, sem_ligacao, sem_odds = [], [], []
    eventos_cache = {}
    for j in [j for _, j in fx.iterrows()] + jogos_tacas(hoje, ate):
        if j.Div in TACAS:
            liga_espn, liga_plantel, nome_liga = TACAS[j.Div]
        else:
            liga_espn, nome_liga = ligas[j.Div]
            liga_plantel = liga_espn
        chave = (liga_espn, j.Date)
        if chave not in eventos_cache:            # ESPN agrupa por dia nos EUA: junta o dia e o seguinte
            eventos_cache[chave] = jogos_espn(liga_espn, j.Date) + jogos_espn(liga_espn, j.Date + pd.Timedelta(days=1))
        ev = ligar(j.HomeTeam, j.AwayTeam, eventos_cache[chave])
        if diagnostico:
            print(f"{j.Div:4} {j.HomeTeam:>18} vs {j.AwayTeam:<18} -> "
                  + (f"{ev['casa']} vs {ev['fora']} (ESPN {ev['id']})" if ev else "SEM LIGAÇÃO"))
        if ev is None:
            sem_ligacao.append(f"{j.HomeTeam} vs {j.AwayTeam}")
            continue
        lm = j.lam if j.Div in TACAS else lambdas_mercado(j)
        if lm is None:
            sem_odds.append(f"{j.HomeTeam} vs {j.AwayTeam}")
            continue
        for lado, eq_id, eq_nome, lam_eq, lam_adv in (("casa", ev["casa_id"], j.HomeTeam, lm[0], lm[1]),
                                                       ("fora", ev["fora_id"], j.AwayTeam, lm[1], lm[0])):
            melhor = None
            for p in quotas(plantel(liga_plantel, eq_id)):
                prob = prob_primeiro(lam_eq, lam_adv, p["quota"])
                if diagnostico and p["quota"] >= MIN_QUOTA:
                    print(f"      {eq_nome}: {p['nome']} quota {p['quota']:.0%} | P {prob:.1%} | {p['lesao']}")
                if melhor is None or p["quota"] > melhor[0]["quota"]:
                    melhor = (p, prob)
            if melhor:                                # o jogador de quem cada equipa mais depende
                p, prob = melhor
                candidatos.append({
                    "data_jogo": f"{j.Date:%Y-%m-%d}", "hora": str(j.get("Time", "")), "liga": j.Div,
                    "nome_liga": nome_liga, "casa": j.HomeTeam, "fora": j.AwayTeam, "evento_espn": ev["id"],
                    "jogador": p["nome"], "id_jogador": p["id"], "equipa": eq_nome, "quota": round(p["quota"], 3),
                    "golos_jogador": int(p["golos"]), "remates_baliza_jogador": int(p["remates_baliza"]),
                    "golos_equipa": int(p["golos_equipa"]), "jogos_equipa": int(p["jogos_equipa"]),
                    "lam_equipa": round(lam_eq, 2), "lam_adversario": round(lam_adv, 2),
                    "p_primeiro": round(prob, 4), "odd_justa": round(1 / prob, 2),
                    "odd_minima": round(MARGEM_VALOR / prob, 2), "lesao": p["lesao"], "lado": lado,
                    "cumpre": "S" if p["quota"] >= MIN_QUOTA and prob >= MIN_PROB else "N"})
    C = pd.DataFrame(candidatos)
    # destaque = jogos em que pelo menos um jogador cumpre os critérios: só esses vão na mensagem.
    # O registo guarda todos os jogos, porque só se sabe depois quais tinham 1GV na casa (jogos_1gv.csv).
    if len(C):
        C["destaque"] = C.evento_espn.isin(set(C.loc[C.cumpre == "S", "evento_espn"]))
        C = C.assign(_o=C.lado.map({"casa": 0, "fora": 1})).sort_values(["data_jogo", "hora", "evento_espn", "_o"])
        C = C.drop(columns="_o")
    return C, sem_ligacao, sem_odds


# ------------------------------ registo ------------------------------
def ler_registo():
    if os.path.exists(FICHEIRO_REGISTO):
        return pd.read_csv(FICHEIRO_REGISTO, dtype=str).fillna("")
    return pd.DataFrame(columns=COLUNAS_REGISTO)


def marcadores(ev):
    """Ids dos jogadores que marcaram no jogo (sem autogolos)."""
    ids = set()
    for d in ev.get("golos") or []:
        if d.get("scoringPlay") and not d.get("ownGoal") and not d.get("shootout"):
            for at in (d.get("athletesInvolved") or [])[:1]:
                ids.add(str(at.get("id", "")))
    return ids


def primeiro_marcador(ev):
    """(id, nome) de quem marcou o 1.º golo (sem autogolos), ("", "sem golos") ou None se não houver dados."""
    golos = []
    for d in ev.get("golos") or []:
        if not d.get("scoringPlay") or d.get("ownGoal") or d.get("shootout"):
            continue
        at = (d.get("athletesInvolved") or [{}])[0]
        golos.append((float((d.get("clock") or {}).get("value") or 0), str(at.get("id", "")), at.get("displayName", "?")))
    if golos:
        golos.sort()
        return golos[0][1], golos[0][2]
    return ("", "sem golos") if ev.get("terminado") else None


def preencher_resultados(R, hoje):
    pend = R[(R.primeiro_marcador == "") & (pd.to_datetime(R.data_jogo) < hoje)]
    cache = {}
    from marcadores_hoje import LIGAS       # as ligas dos jogos que o onzes_1gv.py pode acrescentar ao registo
    for i, r in pend.iterrows():
        liga_espn = (LIGAS.get(r.liga) or TACAS.get(r.liga) or (None,))[0]
        if not liga_espn:
            continue
        d = pd.Timestamp(r.data_jogo)
        if (liga_espn, d) not in cache:
            cache[(liga_espn, d)] = {e["id"]: e for e in jogos_espn(liga_espn, d) + jogos_espn(liga_espn, d + pd.Timedelta(days=1))}
        ev = cache[(liga_espn, d)].get(str(r.evento_espn))
        if not ev or not ev["terminado"]:
            continue
        pm = primeiro_marcador(ev)
        if pm is None:
            continue
        R.at[i, "primeiro_marcador"] = pm[1]
        R.at[i, "acertou"] = "S" if pm[0] and pm[0] == str(r.id_jogador) else "N"
        R.at[i, "marcou"] = "S" if str(r.id_jogador) in marcadores(ev) else "N"
    return R


def resumo(R):
    F = R[R.acertou.isin(["S", "N"]) & (R.get("cumpre", "S").replace("", "S") == "S")].copy()
    if not len(F):
        return "📒 Registo: ainda sem jogos terminados."
    F["p"] = pd.to_numeric(F.p_primeiro, errors="coerce")
    t = (f"📒 Registo: {len(F)} jogador(es) ⭐ avaliado(s) | marcaram o 1.º golo {int((F.acertou == 'S').sum())} "
         f"(o modelo esperava {F.p.sum():.1f})".replace(".", ",").replace("1,º", "1.º"))
    if "marcou" in F.columns and F.marcou.isin(["S", "N"]).any():
        t += f" | marcaram no jogo {int((F.marcou == 'S').sum())}"
    F["oc"] = pd.to_numeric(F.odd_casa.str.replace(",", "."), errors="coerce")
    F["om"] = pd.to_numeric(F.odd_minima, errors="coerce")
    A = F[F.oc.notna() & (F.oc >= F.om)]
    if len(A):
        lucro = ((A.acertou == "S") * A.oc).sum() - len(A)
        t += f"\n   Apostas com odd da casa ≥ odd mínima: {len(A)} | resultado {num(lucro) if lucro < 0 else '+' + num(lucro)} unidades (1 por aposta)"
    return t


def guardar_registo(R, C):
    agora = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if len(C):
        novos = C.assign(registado_em=agora, odd_casa="", primeiro_marcador="", acertou="")
        novos = novos[[c for c in COLUNAS_REGISTO if c in novos.columns]].astype(str)
        chave = ["evento_espn", "id_jogador"]
        existentes = set(map(tuple, R[chave].astype(str).values)) if len(R) else set()
        novos = novos[[tuple(x) not in existentes for x in novos[chave].values]]
        if os.path.exists(FICHEIRO_ENVIADOS):      # com o alerta do onze enviado, os marcadores desse jogo já não mudam
            jogo = ["data_jogo", "casa", "fora"]
            enviados = set(map(tuple, pd.read_csv(FICHEIRO_ENVIADOS, dtype=str)[jogo].values))
            novos = novos[[tuple(x) not in enviados for x in novos[jogo].values]]
        # enviada a previsão das 08:00, valem os marcadores dela (sem lesionados) até sair o onze
        if os.path.exists(FICHEIRO_PREVISAO) and os.path.exists(FICHEIRO_JOGOS_1GV):
            dias = set(pd.read_csv(FICHEIRO_PREVISAO, dtype=str).data_jogo)
            lista = set(map(tuple, pd.read_csv(FICHEIRO_JOGOS_1GV, dtype=str)[["data_jogo", "casa", "fora"]].values))
            ja = set(map(tuple, R[["data_jogo", "casa", "fora", "equipa"]].values)) if len(R) else set()
            novos = novos[[not (x[0] in dias and tuple(x[:3]) in lista and tuple(x) in ja)
                           for x in novos[["data_jogo", "casa", "fora", "equipa"]].values]]
        R = pd.concat([R, novos], ignore_index=True)
    R = R.reindex(columns=COLUNAS_REGISTO).fillna("")
    R.to_csv(FICHEIRO_REGISTO, index=False, encoding="utf-8")
    return R


# ------------------------------ mensagem ------------------------------
def pct(x):
    return f"{x:.1%}".replace(".", ",")


def num(x):
    return f"{x:.2f}".replace(".", ",")


def mensagem(C, hoje, sem_ligacao, sem_odds, R):
    linhas = [f"🎯 Primeiro marcador — {hoje:%d/%m/%Y}",
              "Jogos com um jogador de quem a equipa depende para marcar (⭐). Para cada equipa: a probabilidade de "
              "ser esse jogador a marcar quando a equipa marca."]
    if not len(C):
        linhas.append("\nSem jogadores que cumpram os critérios.")
    grupos = C.groupby(["data_jogo", "hora", "casa", "fora", "nome_liga"], sort=False) if len(C) else []
    for (data, hora, casa, fora, liga), g in grupos:
        dia = "HOJE" if pd.Timestamp(data) == hoje else f"{pd.Timestamp(data):%d/%m}"
        linhas.append(f"\n{liga} — {dia} {hora}\n{casa} vs {fora}")
        for _, c in g.iterrows():
            marca = "⭐" if c.cumpre == "S" else "⚽"
            linhas.append(f"{marca} {c.jogador} ({c.equipa}) — {c.golos_jogador} dos {c.golos_equipa} golos da equipa")
            linhas.append(f"   Quando a equipa marca, é ele em {c.quota:.0%} dos golos")
            if c.lesao:
                linhas.append(f"   ⚠️ ESPN indica: {c.lesao}")
    linhas.append("\nAntes de apostar: confirma no onze oficial (~1 h antes) que o jogador é titular, "
                  "e vê quem marca os penáltis.")
    if sem_ligacao:
        linhas.append(f"ℹ️ Jogos sem correspondência na ESPN: {', '.join(sem_ligacao[:6])}")
    if sem_odds:
        linhas.append(f"ℹ️ Jogos sem odds no fixtures.csv: {', '.join(sem_odds[:6])}")
    linhas.append(resumo(R))
    return "\n".join(linhas)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-telegram", action="store_true")
    ap.add_argument("--diagnostico", action="store_true")
    args = ap.parse_args()
    hoje = pd.Timestamp(datetime.now(timezone.utc).date())
    R = preencher_resultados(ler_registo(), hoje)
    C, sem_ligacao, sem_odds = analisar_dia(hoje, diagnostico=args.diagnostico)
    R = guardar_registo(R, C)
    texto = mensagem(C[C.destaque] if len(C) else C, hoje, sem_ligacao, sem_odds, R)
    print(texto)
    if not args.sem_telegram and not args.diagnostico:
        enviar_telegram(texto)


if __name__ == "__main__":
    main()

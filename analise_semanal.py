#!/usr/bin/env python3
"""
CICLO SEMANAL: calibração do filtro 2GV + análise das reapostas por estado do jogo.

PARTE 1 - CALIBRAÇÃO (automática, sem trabalho teu)
  Para cada jogo do historico_jogos.csv que já tem resultado, vai buscar à ESPN a ordem e o minuto dos golos e
  decide se houve 2GV (uma equipa esteve a ganhar por 2+ golos e não acabou a ganhar). Guarda em gv_real.csv.
  Jogos em que uma das equipas marcou menos de 2 golos não podem ter 2GV, e entram sem consultar nada.
  Depois compara o REAL com o PREVISTO pelo mercado, por escalão de 'líder não acaba a ganhar' (o filtro do robô), e calcula:
    - o fator de correção k = real / previsto (com intervalo de confiança);
    - o lucro esperado por jogo para a tua perda inicial, com intervalo de confiança;
    - o limiar mínimo que compensa com esse k, e quantos jogos faltam para ter certeza.
  NÃO altera o filtro do robô: só te diz o que os dados mostram.
  Lista também os "2GV que escaparam" (pagavam a dobrar e estavam fora do filtro) e quanto teria custado um limite que os
  apanhasse. Junta os que registares à mão em gv_escaparam.csv; esses só entram na lista, nunca nas taxas nem nas contas,
  porque são jogos escolhidos por terem dado 2GV.

PARTE 2 - REAPOSTAS
  2a) taxas reais do campo (ESPN): depois de uma equipa ficar a +2, em quantos jogos chega a +1, ao empate, e
      quantas vezes ganha, por minuto em que o estado acontece;
  2b) o teu registo de odds por estado (registo_estados.csv): odds típicas em cada estado e o lucro que cada plano de
      reaposta teria dado com as TUAS odds reais, comparado com o que fizeste.

PARTE 3 - 1GV COM MARCADOR
  Apostas nos 3 resultados às odds normais e escolhes um marcador por equipa; se ele fizer o PRIMEIRO golo do jogo, a aposta
  na equipa dele é paga logo. Paga a dobrar quando o marcador escolhido abre o marcador e a equipa dele não ganha.
  Usa as probabilidades de registo_marcador.csv e compara o previsto com o que aconteceu.
  Só contam os jogos de jogos_1gv.csv, porque a casa não tem 1GV em todos. A perda inicial de cada jogo é calculada com
  odd_1, odd_x e odd_2; sem odds usa perda_pct (em %, ex.: 7.4) e, sem nada, a de --perda. "resultado" (aos 90 minutos) só é
  preciso nas taças, que não estão no historico_jogos.csv.

Uso:
  python analise_semanal.py                       # relatório completo no ecrã (vai à ESPN buscar o que falta)
  python analise_semanal.py --sem-espn            # só com o que já está em gv_real.csv
  python analise_semanal.py --telegram            # envia o resumo para o Telegram
  python analise_semanal.py --perda 0.06          # perda inicial média a usar nas contas (por omissão 7%)
  python analise_semanal.py --estados caminho_ou_url.csv
  python analise_semanal.py --diagnostico         # lista os jogos que não conseguiu ligar à ESPN
"""
import argparse
import math
import os
import re
import sys
import time
import unicodedata
from functools import lru_cache
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from competicoes import SLUGS_TACAS

PASTA = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, PASTA)

# ============================ CONFIGURAÇÃO ============================
FICH_HISTORICO = os.path.join(PASTA, "historico_jogos.csv")
FICH_GV = os.path.join(PASTA, "gv_real.csv")
FICH_ESCAPARAM = os.path.join(PASTA, "gv_escaparam.csv")   # 2GV registados à mão que não vieram no alerta
FICH_MARCADOR = os.path.join(PASTA, "registo_marcador.csv")   # marcadores do 1.º golo (marcador.py)
FICH_1GV = os.path.join(PASTA, "jogos_1gv.csv")   # jogos em que a casa tinha 1GV (indicados à mão)
FICH_ESTADOS = os.path.join(PASTA, "registo_estados.csv")
LIM_FOLHA = (0.65, 0.13)    # escolha pela folha: BTTS e resultados raros (LIM_BTTS e LIM_RAROS em alertas_futebol.py)
INICIO_COMPARACAO = "2026-12-28"      # desde quando se comparam os jogos sugeridos pelas odds com os da folha
LIGAS_COMPARACAO = ("E0", "D1", "D2", "SP1", "P1", "F1", "I1", "T1", "N1")      # sem taças nem Europa: a folha não as calcula
INICIO_FASE = "2026-12-28"      # desde quando o 🔥 (as duas equipas com jogos malucos recentes) fica registado
MIN_MALUCOS = 2             # jogos com 2+ golos de cada lado nos últimos 5, em cada equipa (MIN_MALUCOS em alertas_futebol.py)
# Estudo de 27/12/2026 (35082 jogos de 18 ligas, 2021/22 a 2026/27): com 🔥 pagaram a dobrar 55 de 957 (5,7%), quando se esperavam 43 (4,5%).
# Nesses jogos, pagaram a dobrar 1,19 vezes o que as odds previam; o relatório usa esse fator para dizer quantos se esperavam.
FATOR_ODDS = 1.19
MIN_EVENTOS_COMPARACAO = 25     # jogos pagos a dobrar em cada método antes de se tirar conclusões
LIM_FILTRO = 0.05           # 'líder não acaba a ganhar' pelas odds: filtro dos alertas (LIM_MERCADO_LIDER em alertas_futebol.py)
PERDA_INICIAL = 0.07        # perda média ao apostar nos 3 resultados antes do jogo (muda com --perda)
ODD_MIN_REAPOSTA = 1.30     # regra pessoal: não reaposta abaixo disto
ESCALOES = [(0.0, 0.03), (0.03, 0.04), (0.04, 0.05), (0.05, 0.055), (0.055, 1.0)]
MIN_EVENTOS_DECISAO = 8     # com menos 2GV reais do que isto, o relatório diz sempre "amostra pequena"
LIGAS_ESPN = {"E0": "eng.1", "SP1": "esp.1", "D1": "ger.1", "D2": "ger.2", "I1": "ita.1", "F1": "fra.1",
              "N1": "ned.1", "P1": "por.1", "B1": "bel.1", "SC0": "sco.1", "T1": "tur.1", "G1": "gre.1", **SLUGS_TACAS}
PLANOS = [   # nome, fração do valor da posição a reapostar em cada estado ("+2", "+1" = vantagem de 1, "0" = empate)
    ("Sem reaposta", {}),
    ("100% no +1", {"+1": 1.0}),
    ("50% no +1 + 30% no empate", {"+1": 0.5, "0": 0.30}),
    ("50% no +1 + 25% no empate", {"+1": 0.5, "0": 0.25}),
    ("30% no +2, 50% no +1, 30% no empate", {"+2": 0.30, "+1": 0.5, "0": 0.30}),
    ("Regra por odd (+1 com odd>=1,50: 100%; senão 50%+30%)", "regra"),
]
# =====================================================================
ESPN = "https://site.api.espn.com/apis/site/v2/sports/soccer/{liga}/scoreboard?dates={dia}"
CABECALHOS = {"User-Agent": "Mozilla/5.0 (alertas-futebol; uso pessoal)"}
COL_GV = ["data_jogo", "liga", "casa", "fora", "resultado", "gv", "nao_ganhou", "sequencia", "fonte"]


# ------------------------------ utilitários ------------------------------
def pc(x, d=1):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    return f"{100 * x:.{d}f}%".replace(".", ",")


def nr(x, d=2):
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x:.{d}f}".replace(".", ",")


def wilson(k, n, z=1.96):
    if n == 0:
        return 0.0, 1.0
    p = k / n
    den = 1 + z * z / n
    c = p + z * z / (2 * n)
    a = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (c - a) / den), min(1.0, (c + a) / den)


def razao_ic(y, p, n_boot=4000, seed=7):
    """k = soma(reais) / soma(previstos), com intervalo de 95% por bootstrap sobre os jogos."""
    y, p = np.asarray(y, float), np.asarray(p, float)
    if len(y) == 0 or p.sum() <= 0:
        return float("nan"), (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(y), size=(n_boot, len(y)))
    ks = y[idx].sum(axis=1) / p[idx].sum(axis=1)
    return y.sum() / p.sum(), (float(np.percentile(ks, 2.5)), float(np.percentile(ks, 97.5)))


def ev_jogo(p, L):
    """Lucro esperado por jogo, em fração da stake: p*(1-2L) - (1-p)*L = p*(1-L) - L."""
    return p * (1 - L) - L


def jogos_necessarios(p, L, z=1.96):
    """Nº de jogos (apostados) para o lucro esperado ficar acima de zero com 95% de confiança, se o p real for este."""
    ev = ev_jogo(p, L)
    if ev <= 0:
        return None
    sigma = (1 - L) * math.sqrt(p * (1 - p))
    return int(math.ceil((z * sigma / ev) ** 2))


def _norm(s):
    n = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().lower()
    return " ".join("".join(ch if ch.isalnum() else " " for ch in n).split())


def _coluna(nome):
    return re.sub(r"[^a-z0-9]+", "_", _norm(nome)).strip("_")


def _num(x):
    s = str(x).strip().replace("%", "").replace("€", "").replace(",", ".")
    try:
        return float(s)
    except ValueError:
        return float("nan")


def _data(x):
    s = str(x).strip()
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    try:
        return pd.to_datetime(s, dayfirst=True).strftime("%Y-%m-%d")
    except (ValueError, TypeError):
        return ""


# ------------------------------ dados ------------------------------
def ler_historico(caminho=FICH_HISTORICO):
    df = pd.read_csv(caminho, dtype=str, keep_default_na=False)
    df["p"] = pd.to_numeric(df["m_p2gv"], errors="coerce")
    df["lc"] = pd.to_numeric(df["m_lam_c"], errors="coerce")
    df["lf"] = pd.to_numeric(df["m_lam_f"], errors="coerce")
    g = df["resultado"].str.extract(r"^\s*(\d+)\s*-\s*(\d+)\s*$")
    df["gc"] = pd.to_numeric(g[0])
    df["gf"] = pd.to_numeric(g[1])
    return df


def _ler_tabela(origem):
    """Lê um CSV que pode ter vírgulas, ponto e vírgula ou tabulações (por exemplo, colado de uma folha)."""
    sep = ","
    if not str(origem).startswith("http"):
        with open(origem, encoding="utf-8-sig") as f:
            cab = f.readline()
        if "\t" in cab and "," not in cab:
            sep = "\t"
        elif ";" in cab and "," not in cab:
            sep = ";"
    return pd.read_csv(origem, dtype=str, keep_default_na=False, sep=sep, encoding="utf-8-sig" if sep != "," else None)


def ler_gv():
    g = _ler_tabela(FICH_GV) if os.path.exists(FICH_GV) else pd.DataFrame(columns=COL_GV)
    for c in COL_GV:
        if c not in g.columns:
            g[c] = ""
    g = g[COL_GV]
    return g[(g["casa"].str.strip() != "") & (g["data_jogo"].str.strip() != "")].reset_index(drop=True)   # sem linhas em branco


def guardar_gv(g):
    g = g[g["casa"].str.strip() != ""]
    g = g.sort_values(["data_jogo", "liga", "casa"], kind="stable")
    g.to_csv(FICH_GV, index=False, encoding="utf-8")


# ------------------------------ ESPN: golos minuto a minuto ------------------------------
_ESPN = {"falhas": 0}
MAX_FALHAS_SEGUIDAS = 4


def _get_json(url, tentativas=2):
    import requests
    for i in range(1, tentativas + 1):
        try:
            r = requests.get(url, headers=CABECALHOS, timeout=30)
            if r.status_code == 200:
                return r.json()
            print(f"AVISO: HTTP {r.status_code} em {url} (tentativa {i}/{tentativas})")
        except (requests.RequestException, ValueError) as e:
            print(f"AVISO: {type(e).__name__} em {url} (tentativa {i}/{tentativas})")
        if i < tentativas:
            time.sleep(2 * i)
    return None


def eventos_espn(slug, dia, cache):
    """Jogos da ESPN num dia (e no seguinte, por causa dos fusos horários), com golos e resultado final."""
    chave = (slug, dia)
    if chave in cache:
        return cache[chave]
    d0 = datetime.strptime(dia, "%Y-%m-%d")
    out, vistos = [], set()
    for d in (d0, d0 + timedelta(days=1)):
        js = _get_json(ESPN.format(liga=slug, dia=f"{d:%Y%m%d}"))
        _ESPN["falhas"] = _ESPN["falhas"] + 1 if js is None else 0
        for ev in (js or {}).get("events", []):
            try:
                if str(ev["id"]) in vistos:
                    continue
                comp = ev["competitions"][0]
                eq = {c["homeAway"]: c for c in comp["competitors"]}
                vistos.add(str(ev["id"]))
                out.append({"id": str(ev["id"]),
                            "casa_id": str(eq["home"]["team"]["id"]), "casa": eq["home"]["team"].get("displayName", ""),
                            "fora_id": str(eq["away"]["team"]["id"]), "fora": eq["away"]["team"].get("displayName", ""),
                            "casa_curto": eq["home"]["team"].get("shortDisplayName", ""),
                            "fora_curto": eq["away"]["team"].get("shortDisplayName", ""),
                            "gc": _num(eq["home"].get("score", "")), "gf": _num(eq["away"].get("score", "")),
                            "terminado": bool(ev.get("status", {}).get("type", {}).get("completed")),
                            "golos": comp.get("details", [])})
                if "AET" in ev["status"]["type"].get("name", "") or "PEN" in ev["status"]["type"].get("name", ""):
                    so_90_minutos(out[-1])
            except (KeyError, IndexError, TypeError):
                continue
    cache[chave] = out
    return out


def so_90_minutos(ev):
    """Jogo com prolongamento: deixa no evento só os golos e o resultado aos 90 minutos (é isso que conta nas apostas)."""
    s = sequencia_de_evento(ev, ev["gc"], ev["gf"])
    if s is None:                       # golos incompletos: não dá para saber o resultado aos 90
        ev["terminado"], ev["gc"], ev["gf"] = False, None, None
        return
    minuto = lambda t: int(re.match(r"\d+", t).group())
    lados = [l for m, l in s[1] if minuto(m) <= 90]
    ev["golos"] = [d for d in ev["golos"] if d.get("scoringPlay") and minuto(_minuto_txt(d.get("clock"))) <= 90]
    ev["gc"], ev["gf"] = lados.count("C"), lados.count("F")


def ligar_evento(casa, fora, gc, gf, eventos):
    """Evento da ESPN do jogo: primeiro pelos nomes; se falhar, pelo resultado final (só se for único naquele dia)."""
    from marcador import ligar, parecenca
    ev = ligar(casa, fora, eventos)
    if ev:
        return ev
    cand = [e for e in eventos if e["terminado"] and e["gc"] == gc and e["gf"] == gf
            and max(parecenca(casa, e["casa"]), parecenca(casa, e["casa_curto"]),
                    parecenca(fora, e["fora"]), parecenca(fora, e["fora_curto"])) >= 0.35]
    return cand[0] if len(cand) == 1 else None


def _minuto_txt(clock):
    dv = str((clock or {}).get("displayValue") or "").replace("'", "").replace(" ", "")
    if re.fullmatch(r"\d+(\+\d+)?", dv):
        return dv + "'"
    seg = float((clock or {}).get("value") or 0)
    return f"{int(seg // 60) + 1}'"


def golos_do_evento(ev, inverter_autogolos=False):
    """Lista ordenada [(minuto_txt, 'C'|'F')] a partir dos 'details' da ESPN, ou None se não der para ler."""
    out = []
    for d in ev.get("golos") or []:
        if not d.get("scoringPlay") or d.get("shootout"):
            continue
        tid = str((d.get("team") or {}).get("id", ""))
        if tid == ev["casa_id"]:
            lado = "C"
        elif tid == ev["fora_id"]:
            lado = "F"
        else:
            return None
        if d.get("ownGoal") and inverter_autogolos:
            lado = "F" if lado == "C" else "C"
        seg = float((d.get("clock") or {}).get("value") or 0)
        out.append((seg, _minuto_txt(d.get("clock")), lado))
    out.sort(key=lambda x: x[0])
    return [(m, l) for _, m, l in out]


def sequencia_de_evento(ev, gc, gf):
    """(sequencia_txt, passos) se a soma dos golos da ESPN bate certo com o resultado do football-data; senão None.
    Nos autogolos, a ESPN pode atribuir o golo a qualquer das equipas: testa as duas leituras e fica com a que bate."""
    tem_ag = any(d.get("ownGoal") for d in ev.get("golos") or [])
    for inv in ([False, True] if tem_ag else [False]):
        golos = golos_do_evento(ev, inv)
        if golos is None:
            return None
        c = sum(1 for _, l in golos if l == "C")
        f = len(golos) - c
        if (c, f) == (int(gc), int(gf)):
            c = f = 0
            passos = []
            for m, l in golos:
                c += l == "C"
                f += l == "F"
                passos.append(f"{m} {c}-{f}")
            return "; ".join(passos), golos
    return None


RX_PASSO = re.compile(r"(\d+)(?:\+(\d+))?'\s+(\d+)-(\d+)")


def parse_sequencia(s):
    """'12' 1-0; 30' 2-0; 45+2' 2-1' -> [(minuto, golosC, golosF)]"""
    return [(int(a) + (int(b) if b else 0), int(c), int(d)) for a, b, c, d in RX_PASSO.findall(str(s))]


def estados_do_jogo(passos, gc, gf):
    """Primeira equipa a ficar a +2 e os primeiros momentos seguintes de +1 e de empate.
    Devolve (lider 'C'/'F', {'+2': (min,c,f), '+1': ..., '0': ...}, lider_ganhou) ou None se nunca houve +2."""
    lider, est = None, {}
    for minuto, c, f in passos:
        d = c - f
        if lider is None:
            if abs(d) >= 2:
                lider = "C" if d > 0 else "F"
                est["+2"] = (minuto, c, f)
            continue
        dl = d if lider == "C" else -d
        if "+1" not in est and dl == 1:
            est["+1"] = (minuto, c, f)
        if "0" not in est and dl <= 0:
            est["0"] = (minuto, c, f)
    if lider is None:
        return None
    ganhou = (gc > gf) if lider == "C" else (gf > gc)
    return lider, est, bool(ganhou)


def eventos_da_sequencia(passos, gc, gf):
    """Dois eventos, que não são a mesma coisa:
      gv         = depois de uma equipa estar a +2, o jogo ficou empatado (é o que o robô prevê e tu registas);
      nao_ganhou = alguma equipa esteve a +2 e NÃO acabou a ganhar (é o que paga o extra: o líder já foi pago e o
                   empate ou o adversário também pagam). O Groningen 6-5 foi gv mas não foi nao_ganhou."""
    vencedor = "C" if gc > gf else "F" if gf > gc else "E"
    lideres = set()
    gv = False
    for _, c, f in passos:
        if c == f and lideres:
            gv = True
        if c - f >= 2:
            lideres.add("C")
        if f - c >= 2:
            lideres.add("F")
    return gv, any(l != vencedor for l in lideres)


def p_eventos(lc, lf, nmax=16):
    """(P(gv), P(nao_ganhou)) com golos a ritmo constante (Poisson), por programação dinâmica sobre a ordem dos golos."""
    lc, lf = round(float(lc), 3), round(float(lf), 3)
    return _p_eventos(lc, lf, nmax)


@lru_cache(maxsize=None)
def _p_eventos(lc, lf, nmax):
    tot = lc + lf
    if tot <= 0:
        return 0.0, 0.0
    q = lc / tot
    dist = {(0, 0, 0, 0): 1.0}          # (diferença, casa já esteve a +2, fora já esteve a +2, já houve empate depois do +2)
    e1 = e2 = 0.0
    pn = math.exp(-tot)
    for n in range(0, nmax + 1):
        if n > 0:
            pn *= tot / n
        a = b = 0.0
        for (d, lc_, lf_, lv), pr in dist.items():
            if lv:
                a += pr
            if (lc_ and d <= 0) or (lf_ and d >= 0):
                b += pr
        e1 += pn * a
        e2 += pn * b
        nd = {}
        for (d, lc_, lf_, lv), pr in dist.items():
            for dd, pp in ((1, q), (-1, 1 - q)):
                d2 = d + dd
                key = (d2, int(lc_ or d2 >= 2), int(lf_ or d2 <= -2), int(lv or (d2 == 0 and (lc_ or lf_))))
                nd[key] = nd.get(key, 0.0) + pr * pp
        dist = nd
    return e1, e2


def atualizar_gv(h, usar_espn=True, desde=None):
    """Acrescenta a gv_real.csv os jogos fechados do histórico que ainda não lá estão.
    Linhas com fonte=manual (as tuas) mandam: a ESPN só lhes acrescenta a sequência e avisa se discordar.
    Devolve (gv, falhas, divergencias)."""
    g = ler_gv()
    chave = lambda r: (r.data_jogo, r.casa, r.fora)
    feitos = {chave(r) for r in g.itertuples() if r.gv in ("S", "N") and r.fonte != "manual"}
    manuais = {chave(r): i for i, r in zip(g.index, g.itertuples()) if r.gv in ("S", "N") and r.fonte == "manual"}
    pend = h[[(r.resultado != "" and pd.notna(r.gc) and chave(r) not in feitos) for r in h.itertuples()]]
    if desde:
        pend = pend[pend.data_jogo >= desde]
    falhas, novos, diverg = [], [], []
    if usar_espn and len(pend):
        cache = {}
        for (liga, dia), grp in pend.groupby(["liga", "data_jogo"]):
            slug = LIGAS_ESPN.get(liga)
            if not slug:
                continue
            if _ESPN["falhas"] >= MAX_FALHAS_SEGUIDAS:
                print("AVISO: a ESPN não respondeu várias vezes seguidas; parei por agora (volta a tentar na próxima execução).")
                break
            eventos = eventos_espn(slug, dia, cache)
            for r in grp.itertuples():
                ev = ligar_evento(r.casa, r.fora, r.gc, r.gf, eventos)
                if ev is None:
                    falhas.append((r, "sem ligação à ESPN"))
                    continue
                if not ev["terminado"]:
                    falhas.append((r, "jogo ainda não terminado na ESPN"))
                    continue
                res = sequencia_de_evento(ev, r.gc, r.gf)
                if res is None:
                    falhas.append((r, "golos da ESPN não batem com o resultado"))
                    continue
                seq, _ = res
                e1, e2 = eventos_da_sequencia(parse_sequencia(seq), int(r.gc), int(r.gf))
                gv_s, ng_s = "S" if e1 else "N", "S" if e2 else "N"
                k = chave(r)
                if k in manuais:
                    i = manuais[k]
                    if g.at[i, "gv"] != gv_s or (g.at[i, "nao_ganhou"] in ("S", "N") and g.at[i, "nao_ganhou"] != ng_s):
                        diverg.append(f"{r.data_jogo} {r.casa}–{r.fora} {r.resultado}: ESPN diz 2GV={gv_s}, líder não ganhou={ng_s}; "
                                      f"o teu registo diz 2GV={g.at[i, 'gv']}, líder não ganhou={g.at[i, 'nao_ganhou'] or '?'} (mantive o teu)")
                    if g.at[i, "nao_ganhou"] not in ("S", "N"):
                        g.at[i, "nao_ganhou"] = ng_s
                    g.at[i, "sequencia"] = seq
                    g.at[i, "fonte"] = "manual+espn"
                else:
                    novos.append({"data_jogo": r.data_jogo, "liga": r.liga, "casa": r.casa, "fora": r.fora,
                                  "resultado": r.resultado, "gv": gv_s, "nao_ganhou": ng_s, "sequencia": seq, "fonte": "espn"})
    if novos:
        g = pd.concat([g, pd.DataFrame(novos, columns=COL_GV)], ignore_index=True)
    if novos or diverg or usar_espn:
        if len(g):
            guardar_gv(g)
    return g, falhas, diverg


# ------------------------------ PARTE 1: calibração ------------------------------
def passa_folha(r):
    """O jogo cumpria os critérios da folha com os números guardados? Sem histórico (taças, Europa) usa os do mercado."""
    b, q = _num(r.btts), _num(r.raros9)
    if b is None or q is None or pd.isna(b) or pd.isna(q):
        b, q = _num(r.m_btts), _num(r.m_raros9)
    return b is not None and q is not None and b >= LIM_FOLHA[0] and q >= LIM_FOLHA[1]


def tem_fase(r):
    """🔥: as duas equipas com MIN_MALUCOS ou mais jogos malucos nos últimos 5 (coluna "malucos", por exemplo "2-3"); None se não ficou registado."""
    n = str(getattr(r, "malucos", "") or "").split("-")
    return min(map(int, n)) >= MIN_MALUCOS if len(n) == 2 and all(x.isdigit() for x in n) else None


def dataset_calibracao(h, g):
    """Jogos com resultado e eventos conhecidos: (tabela, pendentes). Quem marcou <2 golos não pode ter 2GV.
    p1 = P(gv) do mercado (m_p2gv); p2 = P(nao_ganhou) calculada com os mesmos golos esperados do mercado."""
    gvmap = {(r.data_jogo, r.casa, r.fora): (r.gv, r.nao_ganhou) for r in g.itertuples() if r.gv in ("S", "N")}
    linhas, pend = [], []
    for r in h.itertuples():
        if r.resultado == "" or pd.isna(r.p) or pd.isna(r.gc):
            continue
        k = (r.data_jogo, r.casa, r.fora)
        if k in gvmap:
            y1 = float(gvmap[k][0] == "S")
            y2 = float(gvmap[k][1] == "S") if gvmap[k][1] in ("S", "N") else float("nan")
        elif r.gc < 2 or r.gf < 2:
            y1, y2 = 0.0, 0.0
        else:
            pend.append(r)
            continue
        p2 = p_eventos(r.lc, r.lf)[1] if pd.notna(r.lc) and pd.notna(r.lf) else float("nan")
        linhas.append({"data_jogo": r.data_jogo, "liga": r.liga, "casa": r.casa, "fora": r.fora,
                       "resultado": r.resultado, "p1": r.p, "p2": p2, "y1": y1, "y2": y2, "folha": passa_folha(r),
                       "so_folha": pd.notna(_num(r.btts)) and passa_folha(r), "fase": tem_fase(r)})
    return pd.DataFrame(linhas, columns=["data_jogo", "liga", "casa", "fora", "resultado", "p1", "p2", "y1", "y2", "folha", "so_folha", "fase"]), pend


def _grupo(d, y, p):
    d = d.dropna(subset=[y, p])
    n = len(d)
    if n == 0:
        return None
    k = int(d[y].sum())
    kk, ic = razao_ic(d[y], d[p])
    lo, hi = wilson(k, n)
    return {"n": n, "k": k, "real": k / n, "lo": lo, "hi": hi, "prev": float(d[p].mean()), "razao": kk, "razao_ic": ic}


def _linha_grupo(nome, d):
    g1, g2 = _grupo(d, "y1", "p1"), _grupo(d, "y2", "p2")
    if g1 is None:
        return [f"{nome}: sem jogos"]
    out = [f"{nome}: {g1['n']} jogos"]
    out.append(f"   2GV (empate depois de +2): {g1['k']} ({pc(g1['real'])} [{pc(g1['lo'])}; {pc(g1['hi'])}]) · mercado previa {pc(g1['prev'])}")
    if g2:
        out.append(f"   líder não acabou a ganhar: {g2['k']} ({pc(g2['real'])} [{pc(g2['lo'])}; {pc(g2['hi'])}]) · previsto {pc(g2['prev'])}")
    return out


def relatorio_calibracao(D, pend, L, hoje):
    """Devolve (linhas_resumo, linhas_detalhe) em texto. O dinheiro depende de 'nao_ganhou' (p2), não do 2GV (p1)."""
    res, det = [], []
    n = len(D)
    if n == 0:
        return ["Ainda não há jogos com resultado e odds do mercado para calibrar."], []
    d0, d1 = D.data_jogo.min(), D.data_jogo.max()
    res.append(f"📊 Calibração do 2GV · {d0[8:]}/{d0[5:7]} a {d1[8:]}/{d1[5:7]}")
    res.append(f"{n} jogos analisados: {int(D.y1.sum())} com 2GV (empate depois de +2) e {int(D.y2.sum())} em que o líder não acabou a ganhar.")
    if pend:
        res.append(f"⚠️ {len(pend)} jogo(s) com 2+ golos de cada lado ainda sem sequência. Ficam de fora, por isso os números reais podem estar subestimados.")

    F, O = D[D.p2 >= LIM_FILTRO], D[~(D.p2 >= LIM_FILTRO)]
    E = D[D.folha.astype(bool)]
    res.append("")
    for nome, d in ((f"Filtro das odds ≥{pc(LIM_FILTRO)} (alertas)", F), ("Pela folha", E), ("Fora do filtro", O)):
        res += _linha_grupo(nome, d)

    t1, t2 = _grupo(D, "y1", "p1"), _grupo(D, "y2", "p2")
    be = L / (1 - L)
    res.append("")
    if t1 and t2:
        (a1, a2), (b1, b2) = t1["razao_ic"], t2["razao_ic"]
        res.append(f"Fator de correção (real ÷ previsto): 2GV {nr(t1['razao'])} [{nr(a1)}; {nr(a2)}] · líder não ganhou {nr(t2['razao'])} [{nr(b1)}; {nr(b2)}]")
    res.append(f"O dinheiro vem de 'líder não acabou a ganhar'. Com perda inicial de {pc(L)}, o break-even é {pc(be)} desses jogos.")
    if t2 and t2["k"] >= MIN_EVENTOS_DECISAO and t2["razao"] > 0:
        lim = be / t2["razao"]
        lo_ = be / t2["razao_ic"][1] if t2["razao_ic"][1] > 0 else float("nan")
        hi_ = be / t2["razao_ic"][0] if t2["razao_ic"][0] > 0 else float("nan")
        res.append(f"Limiar do filtro (líder não ganha, pelo mercado) que compensa com estes dados: ≥ {pc(lim)}"
                   + (f" [{pc(lo_)}; {pc(hi_)}]" if not math.isnan(hi_) else f" [{pc(lo_)}; sem limite superior]"))

    res.append("")
    prev2F = float(F.dropna(subset=["p2"]).p2.mean()) if len(F.dropna(subset=["p2"])) else float("nan")
    if t2 and not math.isnan(prev2F):
        kk, (klo, khi) = t2["razao"], t2["razao_ic"]
        ev, evlo, evhi = ev_jogo(kk * prev2F, L), ev_jogo(klo * prev2F, L), ev_jogo(khi * prev2F, L)
        prev_ev = ev_jogo(prev2F, L)
        dias = max(1, (datetime.strptime(d1, "%Y-%m-%d") - datetime.strptime(d0, "%Y-%m-%d")).days + 1)
        ritmo = t2["k"] / dias * 7
        if t2["k"] >= MIN_EVENTOS_DECISAO:
            res.append(f"Lucro esperado por jogo do filtro: {'+' if ev >= 0 else ''}{pc(ev)} da stake [{pc(evlo)}; {pc(evhi)}]")
            res.append(f"   (usa o fator de correção de TODOS os jogos analisados, que converge muito mais depressa do que só com os do filtro; "
                       f"sem correção seria {'+' if prev_ev >= 0 else ''}{pc(prev_ev)}). Casos 'líder não ganhou' a entrar por semana: ~{nr(ritmo, 1)}.")
        else:
            res.append(f"Lucro esperado por jogo do filtro: ainda sem dados reais suficientes. Só com o previsto pelo mercado "
                       f"(sem correção) seria {'+' if prev_ev >= 0 else ''}{pc(prev_ev)}.")
        if t2["k"] < MIN_EVENTOS_DECISAO:
            sem = "🟡"
            txt = (f"amostra ainda pequena ({t2['k']} jogos em que o líder não ganhou, no total; só decido com {MIN_EVENTOS_DECISAO}+). "
                   "Não mexer no filtro nem nas stakes.")
        elif t2["k"] < 25:
            sem = "🟡"
            txt = (f"{t2['k']} casos no total: o intervalo ainda é largo e serve só de indicação "
                   f"({'positivo' if ev > 0 else 'negativo'} para já). Luz verde ou vermelha só com 25+ casos.")
        elif evlo > 0:
            sem, txt = "🟢", "o intervalo está todo acima de zero com esta perda inicial. O filtro compensa; mantém."
        elif evhi < 0:
            sem = "🔴"
            txt = ("o intervalo está todo abaixo de zero. Com esta perda inicial o filtro perde: sobe o limiar, "
                   "aposta só em jogos com perda inicial menor.")
        else:
            sem = "🟡"
            txt = "indeciso: o intervalo apanha o zero. Continua a acumular jogos; o intervalo estreita com a raiz do nº de casos."
        res.append(f"{sem} {txt}")

    # --- detalhe ---
    det.append("Por escalão do mercado (líder não ganha):")
    det.append(f"{'escalão':>10} {'n':>4} | {'2GV prev':>8} {'real':>6} {'k':>5} | {'líder não ganhou: prev':>22} {'real':>6} {'k':>5}")
    for lo_, hi_ in ESCALOES:
        d = D[(D.p2 >= lo_) & (D.p2 < hi_)]
        nome = f"<{pc(hi_)}" if lo_ == 0 else (f"≥{pc(lo_)}" if hi_ >= 1 else f"{pc(lo_)}–{pc(hi_)}")
        if len(d) == 0:
            det.append(f"{nome:>10} {0:>4}")
            continue
        d2 = d.dropna(subset=["y2", "p2"])
        det.append(f"{nome:>10} {len(d):>4} | {pc(d.p1.mean()):>8} {pc(d.y1.mean()):>6} {nr(d.y1.sum() / d.p1.sum()):>5} | "
                   f"{pc(d2.p2.mean()):>22} {pc(d2.y2.mean()):>6} {nr(d2.y2.sum() / d2.p2.sum()) if len(d2) and d2.p2.sum() > 0 else '—':>5}")
    det.append("")
    det.append("Limiar (jogos com 'líder não ganha' pelo mercado ≥ t): n · 2GV real · líder não ganhou real · lucro esperado/jogo")
    for t in (0.03, 0.035, 0.04, 0.045, 0.05, 0.055, 0.06):
        d = D[D.p2 >= t].dropna(subset=["y2"])
        if len(d):
            ev = ev_jogo(d.y2.mean(), L)
            det.append(f"  ≥{pc(t)}: {len(d):>4} jogos · {pc(d.y1.mean())} · {pc(d.y2.mean())} · {'+' if ev >= 0 else ''}{pc(ev)}")
    ocor = D[D.y1 == 1].sort_values("data_jogo")
    if len(ocor):
        det.append("")
        det.append("Jogos com 2GV:")
        for r in ocor.itertuples():
            dentro = "no filtro" if r.p2 >= LIM_FILTRO else "FORA do filtro"
            ng = "líder não ganhou" if r.y2 == 1 else ("líder acabou a ganhar" if r.y2 == 0 else "?")
            det.append(f"  {r.data_jogo[8:]}/{r.data_jogo[5:7]} {r.casa}–{r.fora} {r.resultado} · mercado {pc(r.p2)} · {dentro} · {ng}")
    if pend:
        det.append("")
        det.append("Sem sequência (2+ golos de cada lado). Podes acrescentar a gv_real.csv uma linha por jogo (gv=S/N, nao_ganhou=S/N, fonte=manual):")
        for r in pend:
            det.append(f"  {r.data_jogo} {r.liga} {r.casa}–{r.fora} {r.resultado}")
    return res, det


def relatorio_comparacao(D, pend, L):
    """Odds contra folha, nos mesmos dias e nas mesmas ligas, com os jogos sugeridos por cada método desde INICIO_COMPARACAO."""
    d0 = INICIO_COMPARACAO
    out = [f"🆚 Odds contra folha · desde {d0[8:]}/{d0[5:7]}"]
    C = D[(D.data_jogo >= d0) & D.liga.isin(LIGAS_COMPARACAO)].dropna(subset=["y2", "p2"])
    if not len(C):
        return out + ["Ainda não há jogos terminados para comparar."]
    o, f = C.p2 >= LIM_FILTRO, C.so_folha.astype(bool)
    be, pagos = L / (1 - L), []
    for nome, m in (("Odds", o), ("Folha", f), ("Sugeridos pelas duas", o & f), ("Todos os jogos", o | True)):
        d = C[m]
        n, k = len(d), int(d.y2.sum())
        if not n:
            out.append(f"{nome}: ainda sem jogos")
            continue
        ev = 100 * ev_jogo(k / n, L)
        out.append(f"{nome}: {n} jogo{'' if n == 1 else 's'} · 2GV {int(d.y1.sum())} ({pc(d.y1.mean())}) · pagaram a dobrar {k} ({pc(k / n)}) · "
                   f"{'+' if ev >= 0 else ''}{nr(ev)} € por 100 €")
    pagos = [int(C[m].y2.sum()) for m in (o, f)]
    out.append(f"Para não perder, com perda de {pc(L)}, é preciso pagar a dobrar em {pc(be)} dos jogos.")
    n_pend = sum(r.data_jogo >= d0 and r.liga in LIGAS_COMPARACAO for r in pend)
    if n_pend:
        out.append(f"⚠️ {n_pend} jogo(s) ainda sem a sequência dos golos ficam de fora.")
    if min(pagos) < MIN_EVENTOS_COMPARACAO:
        out.append(f"🟡 Ainda é cedo para concluir: só com {MIN_EVENTOS_COMPARACAO} jogos pagos a dobrar em cada método (há {pagos[0]} e {pagos[1]}).")
    else:                                  # diferença entre os jogos sugeridos só por um dos métodos (os comuns não distinguem nada)
        a, b = C[o & ~f].y2, C[f & ~o].y2
        if len(a) and len(b):
            dif, ep = a.mean() - b.mean(), math.sqrt(a.var(ddof=0) / len(a) + b.var(ddof=0) / len(b))
            lo, hi = dif - 1.96 * ep, dif + 1.96 * ep
            out.append("🟢 As odds estão a escolher melhor." if lo > 0 else "🟢 A folha está a escolher melhor." if hi < 0 else
                       "🟡 A diferença entre os dois ainda pode ser sorte.")
    return out


def relatorio_fase(D, pend):
    """Jogos com 🔥 (as duas equipas em fase de jogos malucos): quantos pagaram a dobrar e quantos se esperavam pelas odds."""
    d0 = INICIO_FASE
    out = [f"🔥 Fase de jogos malucos · desde {d0[8:]}/{d0[5:7]}"]
    C = D[(D.data_jogo >= d0) & D.fase.notna()].dropna(subset=["y2", "p2"])
    fogo = C.fase.astype(bool)
    if not fogo.any():
        return out + ["Ainda não há jogos com 🔥 terminados."]
    for nome, d in (("Com 🔥", C[fogo]), ("Com 🔥 e no filtro das odds", C[fogo & (C.p2 >= LIM_FILTRO)]), ("Sem 🔥", C[~fogo])):
        n, k = len(d), int(d.y2.sum())
        if n:
            out.append(f"{nome}: {n} jogo{'' if n == 1 else 's'} · pagaram a dobrar {k} ({pc(k / n)}) · esperados {nr(d.p2.sum() * FATOR_ODDS, 1)}")
    n_pend = sum(r.data_jogo >= d0 and bool(tem_fase(r)) for r in pend)
    if n_pend:
        out.append(f"⚠️ {n_pend} jogo(s) com 🔥 ainda sem a sequência dos golos ficam de fora.")
    if C[fogo].y2.sum() < MIN_EVENTOS_COMPARACAO:
        out.append("🟡 Só informação: ainda há poucos jogos para concluir.")
    return out


def ler_escaparam():
    cols = ["data_jogo", "liga", "casa", "fora", "resultado", "sequencia"]
    m = _ler_tabela(FICH_ESCAPARAM) if os.path.exists(FICH_ESCAPARAM) else pd.DataFrame(columns=cols)
    for c in cols:
        if c not in m.columns:
            m[c] = ""
    return m[(m["casa"].str.strip() != "") & (m["data_jogo"].str.strip() != "")].reset_index(drop=True)


def relatorio_escaparam(h, D, manuais, L, max_linhas=10):
    """2GV que pagavam a dobrar (líder não ganhou) e estavam fora do filtro das odds, com o resultado do filtro."""
    F = D.dropna(subset=["p2", "y2"])
    perdidos = F[(F.y2 == 1) & (F.p2 < LIM_FILTRO)]
    chave = lambda r: (r.data_jogo, r.casa, r.fora)
    jogos = [(r.data_jogo, r.casa, r.fora, r.resultado, r.p2) for r in perdidos.itertuples()]
    fechados = {chave(r) for r in F.itertuples()}
    prob = {chave(r): p_eventos(r.lc, r.lf)[1] for r in h.itertuples() if pd.notna(r.lc) and pd.notna(r.lf)}
    dentro = {k for k, p in prob.items() if p >= LIM_FILTRO}
    for r in manuais.itertuples():          # os já fechados no histórico contam pelos dados reais, não pelo registo manual
        p = prob.get(chave(r), float("nan"))
        if chave(r) not in fechados and chave(r) not in dentro:
            jogos.append((r.data_jogo, r.casa, r.fora, r.resultado or "resultado por confirmar", p))
    if not jogos:
        return ["🔎 2GV que escaparam: nenhum até agora."]
    jogos.sort(key=lambda j: j[0], reverse=True)
    out = [f"🔎 2GV que escaparam ao filtro das odds (pagavam a dobrar): {len(jogos)}"]
    for d, c, f, res, p in jogos[:max_linhas]:
        out.append(f"  {d[8:]}/{d[5:7]} {c}–{f} {res} · " + (f"mercado {pc(p)}" if pd.notna(p) else "sem probabilidade guardada"))
    if len(jogos) > max_linhas:
        out.append(f"  … e mais {len(jogos) - max_linhas}")
    d = F[F.p2 >= LIM_FILTRO]
    if len(d):
        k = int(d.y2.sum())
        out.append(f"Filtro das odds: {len(d)} jogos terminados, {k} a dobrar, {100 * (k * (1 - L) - len(d) * L):+.0f} € "
                   f"(100 € por jogo, perda de {pc(L)}, sem reapostas).")
    return out


# ------------------------------ PARTE 3: 1GV com marcador ------------------------------
def p_nao_ganha_se_abrir(lam_eq, lam_adv, nmax=20):
    """P(a equipa não ganha | foi ela a marcar o primeiro golo), com golos a ritmo constante (Poisson)."""
    tot = lam_eq + lam_adv
    if lam_eq <= 0:
        return float("nan")
    q, pn, soma, abre = lam_eq / tot, math.exp(-tot), 0.0, 1 - math.exp(-tot)
    for n in range(1, nmax + 1):
        pn *= tot / n
        # 1 golo já marcado + k dos n-1 seguintes; não ganha se 1 + k <= n - (1 + k)
        soma += pn * sum(math.comb(n - 1, k) * q ** k * (1 - q) ** (n - 1 - k) for k in range(n) if 2 * (1 + k) <= n)
    return soma / abre


def dataset_1gv(h):
    """Um registo por jogo terminado: P(pagar a dobrar) prevista, se o marcador acertou e se pagou a dobrar."""
    cols = ["data_jogo", "casa", "fora", "resultado", "p_marc", "p", "acertou", "dobro", "quem"]
    if not os.path.exists(FICH_MARCADOR):
        return pd.DataFrame(columns=cols)
    m = _ler_tabela(FICH_MARCADOR)
    for c in ("p_primeiro", "lam_equipa", "lam_adversario"):
        m[c] = pd.to_numeric(m[c], errors="coerce")
    m = m.dropna(subset=["p_primeiro", "lam_equipa", "lam_adversario"])
    m = m.sort_values("p_primeiro", ascending=False).drop_duplicates(["data_jogo", "casa", "fora", "equipa"])  # um por equipa
    golos = {(r.data_jogo, r.casa, r.fora): (r.resultado, r.gc, r.gf) for r in h.itertuples() if pd.notna(r.gc)}
    for r in ler_jogos_1gv().itertuples():
        x = re.match(r"^(\d+)\s*-\s*(\d+)$", r.resultado)
        if x:
            golos.setdefault((r.data_jogo, r.casa, r.fora), (r.resultado, int(x.group(1)), int(x.group(2))))
    linhas = []
    for k, grp in m.groupby(["data_jogo", "casa", "fora"], sort=True):
        if k not in golos or not grp.acertou.isin(["S", "N"]).all():
            continue
        res, gc, gf = golos[k]
        p = sum(r.p_primeiro * p_nao_ganha_se_abrir(r.lam_equipa, r.lam_adversario) for r in grp.itertuples())
        certo = grp[grp.acertou == "S"]
        dobro = False
        if len(certo):
            em_casa = certo.equipa.iloc[0] == k[1]
            dobro = gc <= gf if em_casa else gf <= gc
        linhas.append((*k, res, grp.p_primeiro.sum(), p, bool(len(certo)), bool(dobro),
                       certo.jogador.iloc[0] if len(certo) else ""))
    return pd.DataFrame(linhas, columns=cols)


def ler_jogos_1gv():
    cols = ["data_jogo", "casa", "fora", "odd_1", "odd_x", "odd_2", "perda_pct", "resultado"]
    d = _ler_tabela(FICH_1GV) if os.path.exists(FICH_1GV) else pd.DataFrame(columns=cols)
    for c in cols:
        if c not in d.columns:
            d[c] = ""
        d[c] = d[c].fillna("").astype(str).str.strip()
    d = d[(d.casa != "") & (d.data_jogo != "")].drop_duplicates(["data_jogo", "casa", "fora"], keep="last")
    inv = sum(1 / d[c].map(_num) for c in ("odd_1", "odd_x", "odd_2"))
    d["perda"] = (1 - 1 / inv).fillna(d.perda_pct.map(_num).abs() / 100)
    return d[cols + ["perda"]].reset_index(drop=True)


def relatorio_1gv(M, disp, L, hoje):
    """M = todos os jogos terminados com marcadores registados; disp = jogos em que a casa tinha 1GV. Só contam os comuns."""
    if len(disp) == 0:
        return ["⚽ 1GV com marcador: ainda não há jogos indicados em jogos_1gv.csv."]
    chave = ["data_jogo", "casa", "fora"]
    T = disp[chave + ["perda"]].merge(M, on=chave, how="left")
    faltam = T[T.p.isna() & (T.data_jogo < f"{hoje:%Y-%m-%d}")]
    M = T[T.p.notna()].copy()
    aviso = [f"  ⚠️ sem dados para {len(faltam)} jogo(s) já passado(s) (nome diferente, liga não seguida ou resultado por chegar): "
             + "; ".join(f"{r.casa}–{r.fora}" for r in faltam.head(6).itertuples())] if len(faltam) else []
    if len(M) == 0:
        return ["⚽ 1GV com marcador: ainda sem jogos terminados entre os indicados."] + aviso
    M["dobro"], M["acertou"] = M.dobro.astype(bool), M.acertou.astype(bool)
    M["perda"] = M.perda.fillna(L)
    L = float(M.perda.mean())
    n, k, ac = len(M), int(M.dobro.sum()), int(M.acertou.sum())
    lo, hi = wilson(k, n)
    out = [f"⚽ 1GV com marcador: {n} jogos com 1GV na casa, terminados",
           f"  marcador escolhido fez o 1.º golo: {ac} (previsto {nr(M.p_marc.sum(), 1)})",
           f"  pagavam a dobrar: {k} (previsto {nr(M.p.sum(), 1)}) · real {pc(k / n)} [{pc(lo)}; {pc(hi)}] · previsto {pc(M.p.mean())}",
           f"  com perda média de {pc(L)} precisas de {pc(L / (1 - L))}; perda máxima que compensa pelo previsto: {pc(M.p.mean() / (1 + M.p.mean()))}",
           f"  resultado a 100 € por jogo: {100 * (M.dobro * (1 - M.perda) - M.perda).sum():+.0f} € · esperado pelo modelo: {100 * (M.p * (1 - M.perda) - M.perda).sum():+.0f} €"]
    for r in M[M.dobro].sort_values("data_jogo", ascending=False).head(8).itertuples():
        out.append(f"  {r.data_jogo[8:]}/{r.data_jogo[5:7]} {r.casa}–{r.fora} {r.resultado} · {r.quem}")
    if k < 25:
        out.append(f"  🟡 amostra pequena ({k} casos; só decido com 25+). Não aumentes as apostas por causa disto.")
    elif lo > L / (1 - L):
        out.append("  🟢 mesmo o limite de baixo do intervalo compensa com esta perda.")
    elif hi < L / (1 - L):
        out.append("  🔴 mesmo o limite de cima do intervalo não compensa com esta perda.")
    else:
        out.append("  🟡 indeciso: o intervalo ainda apanha o ponto de equilíbrio.")
    return out + aviso


# ------------------------------ PARTE 2a: taxas reais do campo ------------------------------
def _balde(m):
    return "até 45'" if m <= 45 else "46–60'" if m <= 60 else "61–75'" if m <= 75 else "75'+"


def relatorio_campo(g):
    """Taxas reais, a partir das sequências da ESPN, de cada estado depois de uma equipa ficar a +2."""
    cont = {"+2": [], "+1": [], "0": []}
    for r in g.itertuples():
        if not r.sequencia or not RX_PASSO.search(r.sequencia):
            continue
        m_ = re.match(r"^\s*(\d+)\s*-\s*(\d+)\s*$", r.resultado or "")
        if not m_:
            continue
        gc, gf = int(m_.group(1)), int(m_.group(2))
        e = estados_do_jogo(parse_sequencia(r.sequencia), gc, gf)
        if e is None:
            continue
        _, est, ganhou = e
        for t, (minuto, _, _) in est.items():
            cont[t].append((minuto, ganhou))
    n_jogos = len(cont["+2"])
    linhas = []
    if n_jogos == 0:
        return ["Ainda não há sequências de golos (ESPN) para medir as taxas do campo."]
    linhas.append(f"Taxas reais do campo ({n_jogos} jogos em que uma equipa chegou a +2):")
    for t, nome in (("+2", "ficou a +2"), ("+1", "depois baixou para +1 (2-1, 3-2…)"), ("0", "depois ficou empatado")):
        v = cont[t]
        if not v:
            linhas.append(f"  {nome}: 0 jogos")
            continue
        w = sum(1 for _, x in v if x)
        lo, hi = wilson(w, len(v))
        linhas.append(f"  {nome}: {len(v)} jogos · a equipa que estava a ganhar acaba a ganhar em {w} "
                      f"({pc(w / len(v), 0)} [{pc(lo, 0)}; {pc(hi, 0)}])")
        if t != "+2" and len(v) >= 6:
            partes = []
            for b in ("até 45'", "46–60'", "61–75'", "75'+"):
                vb = [x for m, x in v if _balde(m) == b]
                if vb:
                    partes.append(f"{b}: {sum(vb)}/{len(vb)}")
            linhas.append("      por minuto em que o estado aconteceu → " + " · ".join(partes))
    if len(cont["+1"]) < 30:
        linhas.append("  (amostra pequena: serve para ter uma ideia, não para decidir. Com 30+ jogos no estado +1 passa a servir.)")
    return linhas


# ------------------------------ PARTE 2b: o teu registo de odds por estado ------------------------------
SINONIMOS = {"data_jogo": ["data_jogo", "data"], "casa": ["casa"], "fora": ["fora"], "lider": ["lider"],
             "tipo": ["tipo", "estado"], "placar": ["placar", "resultado_parcial"], "minuto": ["minuto", "min"],
             "odd": ["odd_lider", "odd", "odd_do_lider"], "reaposta": ["reapostei_pct", "reapostei", "reaposta_pct", "reaposta"],
             "perda": ["perda_pct", "perda_inicial", "perda"], "notas": ["notas", "observacoes"]}


def ler_estados(origem):
    try:
        raw = _ler_tabela(origem)
    except Exception as e:
        print(f"AVISO: não consegui ler {origem}: {type(e).__name__}: {e}")
        return None
    raw.columns = [_coluna(c) for c in raw.columns]
    out = pd.DataFrame(index=raw.index)
    for chave, nomes in SINONIMOS.items():
        col = next((n for n in nomes if n in raw.columns), None)
        out[chave] = raw[col] if col else ""
    out = out[~out["notas"].str.contains("EXEMPLO", case=False, na=False)]
    out["data_jogo"] = out["data_jogo"].map(_data)
    out["odd"] = out["odd"].map(_num)
    out["reaposta"] = out["reaposta"].map(_num).fillna(0.0).clip(0, 100) / 100
    out["perda"] = out["perda"].map(_num) / 100
    out["minuto_n"] = out["minuto"].map(lambda x: _num(re.sub(r"[^0-9,.]", "", str(x).split("+")[0])))
    out["tipo"] = out["tipo"].map(_tipo)
    return out[(out.data_jogo != "") & (out.tipo != "") & out.odd.notna() & (out.casa != "") & (out.fora != "")]


def _tipo(x):
    s = _norm(x).replace(" ", "")
    if s in ("+2", "2", "mais2", "plus2", "vantagem2"):
        return "+2"
    if s in ("+1", "1", "mais1", "plus1", "vantagem1"):
        return "+1"
    if s in ("0", "empate", "e", "x", "="):
        return "0"
    return ""


def _liga_jogo(h, data, casa, fora):
    """Linha do historico_jogos.csv que corresponde ao jogo do registo (nomes iguais ou parecidos, no mesmo dia)."""
    from difflib import SequenceMatcher
    d = h[h.data_jogo == data]
    melhor, nota = None, 0.0
    for r in d.itertuples():
        s = SequenceMatcher(None, _norm(casa), _norm(r.casa)).ratio() + SequenceMatcher(None, _norm(fora), _norm(r.fora)).ratio()
        if s > nota:
            melhor, nota = r, s
    return melhor if nota >= 1.3 else None


def lucro_plano(L, estados, plano, lider_ganhou, odd_min=ODD_MIN_REAPOSTA, usar_registado=False):
    """Lucro em fração da stake inicial S. R = S(1-L) é o valor de cada resultado depois da perda inicial.
    Líder ganha: R (pagamento antecipado) + F·R (reapostas) - S - stakes.  Não ganha: 2R - S - stakes."""
    R = 1 - L
    F = custo = 0.0
    for tipo, e in estados.items():
        frac = e["reaposta"] if usar_registado else plano.get(tipo, 0.0)
        if frac <= 0 or e["odd"] <= 1:
            continue
        if not usar_registado and e["odd"] < odd_min:
            continue
        F += frac
        custo += frac * R / e["odd"]
    return (R * (1 + F) if lider_ganhou else 2 * R) - 1 - custo


def plano_regra(estados):
    e1 = estados.get("+1")
    if e1 is not None and e1["odd"] >= 1.50:
        return {"+1": 1.0}
    return {"+1": 0.5, "0": 0.30}


def relatorio_estados(h, E, L):
    if E is None or len(E) == 0:
        return ["Registo de odds por estado: ainda sem jogos (preenche o registo_estados.csv; modelo no repositório)."]
    jogos, sem_res = [], 0
    for (data, casa, fora), grp in E.groupby(["data_jogo", "casa", "fora"], sort=True):
        r = _liga_jogo(h, data, casa, fora)
        if r is None or r.resultado == "" or pd.isna(r.gc):
            sem_res += 1
            continue
        lid = _norm(grp.lider.iloc[0])
        lado = "C" if lid in ("c", "casa", "h", "1") else "F" if lid in ("f", "fora", "a", "2") else \
               ("C" if _norm(casa) in lid or lid in _norm(casa) else "F" if lid else "")
        if lado == "":
            continue
        ganhou = (r.gc > r.gf) if lado == "C" else (r.gf > r.gc)
        est = {}
        for t in grp.itertuples():
            est.setdefault(t.tipo, {"odd": t.odd, "min": t.minuto_n, "reaposta": t.reaposta})
        perda = grp.perda.dropna().iloc[0] if grp.perda.notna().any() else L
        jogos.append({"jogo": f"{casa}–{fora}", "data": data, "est": est, "ganhou": bool(ganhou), "L": perda,
                      "resultado": r.resultado})
    linhas = [f"Registo de odds por estado: {len(jogos)} jogo(s) com resultado" + (f" ({sem_res} a aguardar resultado)" if sem_res else "")]
    if not jogos:
        return linhas
    linhas.append("Odds do líder em cada estado:")
    for t, nome in (("+2", "a +2"), ("+1", "a +1"), ("0", "empate")):
        odds = [j["est"][t]["odd"] for j in jogos if t in j["est"]]
        if odds:
            a = np.array(odds)
            linhas.append(f"  {nome}: {len(a)} jogos · mediana {nr(np.median(a))} · de {nr(a.min())} a {nr(a.max())}"
                          + (f" · ≥{nr(ODD_MIN_REAPOSTA)} em {int((a >= ODD_MIN_REAPOSTA).sum())}" if t != "0" else "")
                          + (f" · ≥1,50 em {int((a >= 1.5).sum())}" if t == "+1" else ""))
    linhas.append("")
    ng = sum(1 for j in jogos if j["ganhou"])
    linhas.append(f"Nestes {len(jogos)} jogos o líder acabou a ganhar em {ng}.")
    if ng == len(jogos):
        linhas.append("⚠️ Enquanto o líder ganhar sempre, qualquer plano com reaposta parece ótimo. Isso é enviesamento: "
                      "as reapostas só perdem nos jogos em que o líder não ganha. Não tires conclusões ainda.")
    linhas.append("Lucro médio por jogo (% da stake) com as tuas odds reais:")
    linhas.append(f"{'plano':<56} {'médio':>7} {'pior':>7} {'melhor':>7}")
    resultados = []
    for nome, plano in PLANOS:
        lucros = []
        for j in jogos:
            p = plano_regra(j["est"]) if plano == "regra" else plano
            lucros.append(lucro_plano(j["L"], j["est"], p, j["ganhou"]))
        resultados.append((nome, lucros))
    lucros = [lucro_plano(j["L"], j["est"], {}, j["ganhou"], usar_registado=True) for j in jogos]
    resultados.append(("O que fizeste (registado)", lucros))
    for nome, lc in resultados:
        a = np.array(lc)
        linhas.append(f"{nome:<56} {pc(a.mean()):>7} {pc(a.min()):>7} {pc(a.max()):>7}")
    # frequência real vs odds
    for t, nome in (("+1", "a +1"), ("0", "empate")):
        v = [(j["est"][t]["odd"], j["ganhou"]) for j in jogos if t in j["est"]]
        if len(v) >= 3:
            impl = np.mean([1 / o for o, _ in v])
            w = sum(1 for _, x in v if x)
            linhas.append(f"{nome}: o líder ganhou {w}/{len(v)} ({pc(w / len(v), 0)}); as odds implicavam {pc(impl, 0)}")
    if len(jogos) < 20:
        linhas.append("(amostra pequena: usa isto para ver as odds que aparecem na prática; só com 30+ jogos a comparação entre planos tem sentido.)")
    return linhas


# ------------------------------ principal ------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-espn", action="store_true")
    ap.add_argument("--telegram", action="store_true")
    ap.add_argument("--perda", type=float, default=PERDA_INICIAL)
    ap.add_argument("--estados", default=None)
    ap.add_argument("--desde", default=None, help="AAAA-MM-DD: ignora jogos anteriores")
    ap.add_argument("--diagnostico", action="store_true")
    a = ap.parse_args()
    L = a.perda
    hoje = datetime.now(timezone.utc)

    h = ler_historico()
    if a.desde:
        h = h[h.data_jogo >= a.desde]
    g, falhas, diverg = atualizar_gv(h, usar_espn=not a.sem_espn, desde=a.desde)
    D, pend = dataset_calibracao(h, g)

    resumo, detalhe = relatorio_calibracao(D, pend, L, hoje)
    escaparam = relatorio_escaparam(h, D, ler_escaparam(), L)
    comparacao = relatorio_comparacao(D, pend, L) + [""] + relatorio_fase(D, pend)
    um_gv = relatorio_1gv(dataset_1gv(h), ler_jogos_1gv(), L, hoje)
    campo = relatorio_campo(g)
    origem = a.estados or os.environ.get("REGISTO_ESTADOS_URL") or (FICH_ESTADOS if os.path.exists(FICH_ESTADOS) else None)
    E = ler_estados(origem) if origem else None
    estados = relatorio_estados(h, E, L) if origem else ["Registo de odds por estado: ainda não tens registo_estados.csv."]

    sem_ligacao = [f"{r.data_jogo} {r.casa}–{r.fora} {r.resultado}: {motivo}" for r, motivo in falhas
                   if a.diagnostico or (r.gc >= 2 and r.gf >= 2)]
    ecran = comparacao + [""] + resumo + [""] + escaparam + [""] + um_gv + [""] + detalhe + ["", "─" * 60] + campo + ["", "─" * 60] + estados
    if diverg:
        ecran += ["", "⚠️ Divergências entre a ESPN e o teu registo:"] + [f"  {x}" for x in diverg]
    if a.diagnostico or sem_ligacao:
        ecran += ["", f"Jogos que não consegui ler na ESPN ({len(sem_ligacao)}; só os que importam, com 2+ golos de cada lado):"] + [f"  {s}" for s in sem_ligacao[:40]]
    print("\n".join(ecran))
    if a.telegram:
        from alertas_futebol import enviar_telegram
        extra = (["", "⚠️ Divergências entre a ESPN e o teu registo:"] + diverg) if diverg else []
        enviar_telegram("\n".join(comparacao + [""] + resumo + [""] + escaparam + [""] + um_gv + [""] + campo + [""] + estados + extra))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Alertas diários de futebol (BTTS + resultados raros) por Telegram.

Replica o "Modelo de Poisson simplificado corrigido" da folha Google Sheets:
  1. Golos esperados = (marcados x sofridos do adversário) / média da liga
  2. Ajuste de vantagem de casa (+5%), mantendo o total de golos
  3. Matriz de Poisson 0..10 x 0..10
  4. Células 0-0, 1-0, 0-1, 1-1 passam a ser a frequência histórica da liga
     (época atual + anterior) = Poisson x alfa
  5. As restantes células são multiplicadas por beta (β). Com NORMALIZAR = True, o β é
     calculado para a matriz somar 100%; com False, β = 1 (como a folha)

Uso:
  python alertas_futebol.py                          # corre os jogos de hoje e envia para o Telegram
  python alertas_futebol.py --sem-telegram           # só imprime
  python alertas_futebol.py --auto                   # modo agendado: só envia quando faz sentido (ver ATRASO/HORA abaixo)
  python alertas_futebol.py --simular SP1 Barcelona Villarreal   # um jogo à escolha (para validar com a folha)
  python alertas_futebol.py --simular MLS "Inter Miami" "Columbus Crew"   # MLS e BRA (Brasileirão); nomes com espaços entre aspas

  python alertas_futebol.py --simular-euro "FC Barcelona" "Paris Saint-Germain FC"   # jogo europeu (nomes como na API)

Cada jogo analisado é guardado em historico_jogos.csv (previsões, jogo ainda por realizar; o resultado final é
preenchido automaticamente nas execuções seguintes). Mostra também golos esperados "ancorados no mercado"
(odds de 1X2 e mais/menos 2,5 golos do próprio fixtures.csv).

Variáveis de ambiente: TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
Opcional (competições europeias): FOOTBALL_DATA_API_KEY (chave gratuita de football-data.org)
"""
import argparse
import difflib
import io
import json
import os
import time
import re
import unicodedata
from datetime import date
from math import exp, factorial

import numpy as np
import pandas as pd
import requests
from concurrent.futures import ThreadPoolExecutor

import odds_espn
from analise_semanal import p_eventos
from competicoes import TACAS_EUROPA

# ============================ CONFIGURAÇÃO ============================
LIGAS = {   # campeonatos seguidos nos alertas; as taças e as provas europeias estão em competicoes.py
    "E0": "Premier League", "SP1": "La Liga", "D1": "Bundesliga", "D2": "2. Bundesliga", "I1": "Serie A", "F1": "Ligue 1",
    "N1": "Eredivisie", "P1": "Liga Portugal", "T1": "Süper Lig",
}
# Divisões vizinhas: usadas SÓ para completar o histórico de equipas promovidas/despromovidas (não geram alertas)
NOMES_DIVISOES = {"E1": "Championship", "E2": "League One", "SP2": "La Liga 2", "D1": "Bundesliga",
                  "I2": "Serie B", "F2": "Ligue 2"}

# Ligas "extra" (MLS, Brasileirão): DESLIGADAS. Para ativar, troca por:
#   {"MLS": {"nome": "MLS", "ficheiro": "USA", "pais": "USA", "liga": "MLS"},
#    "BRA": {"nome": "Brasileirão Série A", "ficheiro": "BRA", "pais": "Brazil", "liga": "Serie A"}}
LIGAS_EXTRA = {}

# Competições europeias (experimental, precisa de FOOTBALL_DATA_API_KEY): DESLIGADAS.
# Para ativar, troca por {"CL": "Liga dos Campeões", "EL": "Liga Europa"}
COMPETICOES_EUROPEIAS = {}

JOGOS_AMOSTRA = 10      # últimos N jogos de cada equipa (casa / fora) para os golos esperados
MIN_JOGOS = 10          # mínimo de jogos de cada equipa para analisar
# Amostra pequena: se uma equipa tem menos de MIN_JOGOS jogos e NÃO é possível completar (ligas sem divisão vizinha,
# como Holanda, Portugal, Bélgica, Escócia, Turquia, Grécia), analisa com os jogos que houver, desde que sejam pelo
# menos MIN_JOGOS_MINIMO. O alerta assinala esses jogos com ⚠️. Põe 0 para desligar.
MIN_JOGOS_MINIMO = 6
PESO_RECENTES = 0.7     # como na folha: 70% para os últimos 5 jogos e 30% para os 5 anteriores
FATOR_CASA = 0.05       # vantagem de casa (5%)

# Equipas promovidas/despromovidas: se tiverem menos de MIN_JOGOS jogos na liga, completam-se os jogos
# em falta (até JOGOS_AMOSTRA) com os da divisão vizinha, ajustados pela diferença de golos entre as duas ligas.
# Equipas com histórico completo NÃO são afetadas. Põe False para desligar.
COMPLETAR_COM_DIVISAO_VIZINHA = False      # a folha não completa: usa só os jogos da liga
MIN_JOGOS_LIGA = 4      # mínimo de jogos na liga atual (nesse campo) para poder completar
VIZINHAS = {"E0": ["E1"], "SP1": ["SP2"], "D1": ["D2"], "D2": ["D1"], "I1": ["I2"], "F1": ["F2"]}
MAX_GOLOS = 10

LIM_BTTS = 0.65         # BTTS >= 65%
LIM_RAROS = 0.13        # eventos raros ("2GV") >= 13%
LIM_BTTS_PERTO = 0.60   # "rés-vés": 2GV cumprido e BTTS entre este valor e LIM_BTTS; aparece no alerta, assinalado
EXIGIR_AMBOS = True     # True = BTTS E raros; False = qualquer um dos dois
# FILTRO PRINCIPAL (desde o backtest de 6066 jogos): "mercado" = probabilidade dos 9 resultados raros calculada
# a partir das odds (Poisson puro com os golos esperados do mercado). Foi a única métrica com poder de separação
# claro (AUC 0,57; top 10% = 22,6% de acertos contra 15,0% da base). "modelo" = critérios antigos (BTTS + raros).
# "mercado_lider" = probabilidade, pelo mercado, de uma equipa chegar a +2 e NÃO acabar a ganhar (empata ou perde). É o único
# caso que dá dinheiro: no 2GV antigo também contava o líder que se deixa empatar e ainda ganha (ex.: 6-5), que não paga nada extra.
# "folha" = igual à folha "2gv previsao" do Google Sheets (New_Model): BTTS >= LIM_BTTS e 2GV (resultados raros) >= LIM_RAROS.
# "ambos" = sugere os jogos das odds (líder não ganha >= LIM_MERCADO_LIDER) e os da folha, cada um identificado, para o relatório
# semanal comparar as duas formas de escolher.
MODO_FILTRO = "ambos"   # "ambos" | "folha" | "mercado_lider" | "mercado_2gv" | "mercado" (9 raros pelo mercado) | "modelo" (critérios antigos)
# Em 205 jogos (7 a 21/12/2026): média 3,8%, máximo 6,6%; >= 5% = 26 jogos; >= 5,5% = 12 jogos.
# Um jogo só compensa se a perda inicial for menor que p / (1 + p): p = 5% -> 4,8%; p = 5,5% -> 5,2%; p = 6% -> 5,7%.
# Se mudares estes dois limites, muda também LIM_FILTRO e LIM_ESTRELA em analise_semanal.py.
LIM_MERCADO_LIDER = 0.05
LIM_ESTRELA_LIDER = 0.05   # ⭐ = chega ao filtro; os outros cartões só completam os TOP_DIA melhores de hoje
# --- os dois limites seguintes só são usados em MODO_FILTRO = "mercado_2gv" ---
# Teste 4 do backtest (6066 jogos): 2GV real estimado = 4,7% na base; top 10% do mercado = 7,0%; top 5% (>= 0,064) = 7,6%;
# top 2% (>= 0,072) = 10,3%. O filtro antigo ficou em 5,1% (igual à base). Equilíbrio sem reaposta = 11,1%.
LIM_MERCADO_P2GV = 0.06    # 2GV real pelo mercado >= 6% (~top 7%: ~3 jogos/semana, mais ao fim de semana). 0,055 = ~5; 0,05 = ~8; 0,07 = ~1
LIM_ESTRELA_P2GV = 0.07    # jogos com 2GV do mercado >= 7% (os melhores do backtest: ~10%) levam ⭐
LIM_MERCADO_RAROS = 0.18   # só usado em MODO_FILTRO = "mercado"
NORMALIZAR = False      # False = números iguais aos da folha (β=1, matriz soma >100%); True = β automático (soma 100%)

# Resultados raros (casa, fora). Os dois últimos (4-2 e 2-4) são necessários para
# reproduzir o 18,49% do exemplo da folha; remove-os se não os quiseres.
RAROS = [(2, 2), (3, 2), (2, 3), (3, 3), (4, 3), (3, 4), (4, 4), (4, 2), (2, 4)]
BAIXOS = [(0, 0), (1, 0), (0, 1), (1, 1)]

DIAS_A_FRENTE = 1       # 0 = só jogos de hoje; 1 = hoje e amanhã
ENVIAR_SE_VAZIO = True  # envia mensagem mesmo sem jogos que cumpram os critérios
# Formato do alerta no Telegram: "imagem" = cartões (cartao_alertas.py, 1 imagem por dia, 10 jogos cada); se a imagem falhar,
# o robô envia o texto. "texto" = só texto. "ambos" = imagem e texto.
FORMATO_ALERTA = "imagem"
TOP_DIA = 5             # só nos modos "mercado_lider" e "mercado_2gv": hoje mostra sempre os N mais prováveis (0 = só os do filtro)
H2H_EPOCAS = 8          # épocas para trás ao procurar os últimos jogos entre as duas equipas (H2H)

# Modo --auto. Regras (horas do Reino Unido = Lisboa):
#  - TODOS OS DIAS: envia à HORA_ALERTA_DIARIO, com os dados que houver. O GitHub atrasa as tarefas agendadas, por isso uma
#    execução que comece até ESPERA_MAX_MIN minutos antes fica à espera da hora; se só começar depois, envia logo.
#  - O football-data.co.uk atualiza o ficheiro de jogos algumas vezes por semana, sem hora fixa. Quando atualiza depois do envio
#    do dia, volta a enviar (ATRASO_APOS_ATUALIZACAO_MIN minutos depois), mas só se entrarem no filtro jogos ainda não avisados.
ATRASO_APOS_ATUALIZACAO_MIN = 10
HORA_ALERTA_DIARIO = "08:00"
ESPERA_MAX_MIN = 180
SEMENTE_UPLOADS = ["2026-11-25T09:32:00+00:00", "2026-11-27T10:25:00+00:00"]   # atualizações já observadas (quarta e sexta)
URL_PAGINA_JOGOS = "https://www.football-data.co.uk/matches.php"
FICHEIRO_ESTADO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "estado.json")
FICHEIRO_HISTORICO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "historico_jogos.csv")
COLUNAS_HISTORICO = ["data_jogo", "hora", "liga", "casa", "fora", "analisado_em", "entrou_filtro",
                     "btts", "raros9", "p2gv", "lam_c", "lam_f",
                     "m_lam_c", "m_lam_f", "m_btts", "m_raros9", "m_p2gv", "aviso",
                     "resultado", "btts_ocorreu", "raros9_ocorreu", "gv_ocorreu", "sequencia"]
URL_FIXTURES = "https://www.football-data.co.uk/fixtures.csv"
URL_LIGA = "https://www.football-data.co.uk/mmz4281/{epoca}/{liga}.csv"
URL_FIXTURES_EXTRA = "https://www.football-data.co.uk/new_league_fixtures.csv"
URL_LIGA_EXTRA = "https://www.football-data.co.uk/new/{ficheiro}.csv"
URL_API = "https://api.football-data.org/v4/competitions/{cod}/matches"
# =====================================================================


def codigo_epoca(d, recuo=0):
    ano = (d.year if d.month >= 7 else d.year - 1) - recuo
    return f"{ano % 100:02d}{(ano + 1) % 100:02d}"


def ler_csv(url, tentativas=4, timeout=45):
    """Descarrega um CSV com novas tentativas (o football-data.co.uk às vezes demora ou falha)."""
    for i in range(1, tentativas + 1):
        try:
            r = requests.get(url, timeout=timeout)
            if r.status_code == 200:
                texto = r.content.decode("utf-8-sig", errors="replace")
                return pd.read_csv(io.StringIO(texto), on_bad_lines="skip")
            if r.status_code == 404:        # o ficheiro não existe (por exemplo, época sem dados)
                return None
            print(f"AVISO: HTTP {r.status_code} em {url} (tentativa {i}/{tentativas})")
        except requests.RequestException as e:
            print(f"AVISO: {type(e).__name__} em {url} (tentativa {i}/{tentativas})")
        if i < tentativas:
            time.sleep(5 * i)
    return None


def _limpar(df):
    df = df[["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG"]].dropna()
    df["Date"] = pd.to_datetime(df["Date"], dayfirst=True, errors="coerce")
    df = df.dropna(subset=["Date"]).sort_values("Date")
    df["FTHG"] = df["FTHG"].astype(int)
    df["FTAG"] = df["FTAG"].astype(int)
    return df


def carregar_historico(liga, hoje):
    partes = []
    for recuo in (0, 1):  # época atual + anterior
        df = ler_csv(URL_LIGA.format(epoca=codigo_epoca(hoje, recuo), liga=liga))
        if df is not None:
            partes.append(df)
    if not partes:
        return None
    return _limpar(pd.concat(partes, ignore_index=True))


def carregar_historico_extra(cfg, hoje):
    """MLS / Brasileirão: um único CSV com todas as épocas; usa o ano atual + o anterior."""
    df = ler_csv(URL_LIGA_EXTRA.format(ficheiro=cfg["ficheiro"]))
    if df is None:
        return None
    if "Country" in df.columns and "League" in df.columns:
        df = df[(df["Country"] == cfg["pais"]) & (df["League"] == cfg["liga"])]
    epoca = pd.to_numeric(df["Season"], errors="coerce")
    df = df[epoca >= hoje.year - 1]
    df = df.rename(columns={"Home": "HomeTeam", "Away": "AwayTeam", "HG": "FTHG", "AG": "FTAG"})
    return _limpar(df)


_CACHE = {}


def carregar(liga, hoje):
    chave = (liga, hoje)
    if chave not in _CACHE:
        if liga in LIGAS_EXTRA:
            _CACHE[chave] = carregar_historico_extra(LIGAS_EXTRA[liga], hoje)
        else:
            _CACHE[chave] = carregar_historico(liga, hoje)
    return _CACHE[chave]


def nome_liga(liga):
    if liga in LIGAS_EXTRA:
        return LIGAS_EXTRA[liga]["nome"]
    if liga in TACAS_EUROPA:
        return TACAS_EUROPA[liga][1]
    if liga in COMPETICOES_EUROPEIAS:
        return COMPETICOES_EUROPEIAS[liga] + " (experimental)"
    return LIGAS[liga]


def pmf(lam, n=MAX_GOLOS):
    return np.array([exp(-lam) * lam ** k / factorial(k) for k in range(n + 1)])


def golos_esperados(media_liga_casa, media_liga_fora, casa_marc, casa_sof, fora_marc, fora_sof):
    base_c = casa_marc * fora_sof / media_liga_casa
    base_f = fora_marc * casa_sof / media_liga_fora
    total = base_c + base_f
    lam_c = base_c * (1 + FATOR_CASA)
    lam_f = max(total - lam_c, 0.05)   # mantém o total de golos
    return lam_c, lam_f


def freq_historica(hist):
    """Frequência de 0-0, 1-0, 0-1 e 1-1 em todos os jogos da liga (época atual + anterior)."""
    n = len(hist)
    return {s: ((hist.FTHG == s[0]) & (hist.FTAG == s[1])).sum() / n for s in BAIXOS}


def matriz(lam_c, lam_f, freq_baixos, normalizar=True):
    P = np.outer(pmf(lam_c), pmf(lam_f))          # linhas = casa, colunas = fora
    mascara = np.ones_like(P, dtype=bool)
    for s in BAIXOS:
        mascara[s] = False
    soma_baixos = sum(freq_baixos.values())
    resto = P[mascara].sum()
    beta = max((1 - soma_baixos) / resto, 0.0) if normalizar else 1.0
    M = P.copy()
    M[mascara] = P[mascara] * beta
    for s in BAIXOS:
        M[s] = freq_baixos[s]                      # = Poisson x alfa
    return M, beta


def prob_2gv(lam_c, lam_f, nmax=16):
    """Probabilidade do 2GV REAL: alguma equipa chega a ter 2 ou mais golos de vantagem e depois se deixa
    empatar ou até perder (a diferença volta a 0 ou passa para o outro lado).
    Pressupostos: golos a ritmo constante; cada golo é da casa com prob. lam_c/(lam_c+lam_f)."""
    p = lam_c / (lam_c + lam_f)
    lam = lam_c + lam_f
    estado = {(0, 0): 1.0}      # (diferença de golos, armado: 0 = ninguém esteve a +2; 1 = casa; -1 = fora)
    feito = 0.0                 # prob. de já ter havido 2GV
    total = 0.0
    for n in range(nmax + 1):
        total += exp(-lam) * lam ** n / factorial(n) * feito
        novo = {}
        for (m, arm), pr in estado.items():
            for nm, q in ((m + 1, p), (m - 1, 1 - p)):
                a_ = arm
                if a_ == 0:
                    if nm >= 2:
                        a_ = 1
                    elif nm <= -2:
                        a_ = -1
                if (a_ == 1 and nm <= 0) or (a_ == -1 and nm >= 0):
                    feito += pr * q
                else:
                    novo[(nm, a_)] = novo.get((nm, a_), 0.0) + pr * q
        estado = novo
    return total


def _probs_1x2(lc, lf):
    P = np.outer(pmf(lc), pmf(lf))
    return np.tril(P, -1).sum(), np.trace(P), np.triu(P, 1).sum()       # casa, empate, fora


def lambdas_mercado(j):
    """Golos esperados implícitos nas odds do fixtures.csv: o total vem do mais/menos 2,5 golos e a repartição
    entre casa e fora do 1X2 (margem das casas removida). Se o site não tiver as odds, usa as da ESPN (coluna odds_espn).
    Devolve (lam_casa, lam_fora) ou None se faltarem odds."""
    def num(*cols):
        for c in cols:
            try:
                v = float(j.get(c))
            except (TypeError, ValueError):
                continue
            if v > 1.0:
                return v
        return None
    h, d, a = num("AvgH", "B365H"), num("AvgD", "B365D"), num("AvgA", "B365A")
    o, u = num("Avg>2.5", "B365>2.5"), num("Avg<2.5", "B365<2.5")
    linha = 2.5
    if None in (h, d, a, o, u):
        e = j.get("odds_espn")
        if not isinstance(e, tuple):
            return None
        h, d, a, linha, o, u = e
        if linha * 2 % 1:                            # linhas asiáticas de quarto (2,25; 2,75) não dão uma probabilidade direta
            return None
    z = 1 / h + 1 / d + 1 / a
    dif = (1 / h - 1 / a) / z                        # P(casa) - P(fora), sem margem
    po = (1 / o) / (1 / o + 1 / u)                   # P(mais golos do que a linha), sem margem

    def p_mais(t):                                   # numa linha inteira, o empate com a linha devolve a aposta
        p = [exp(-t) * t ** k / factorial(k) for k in range(int(linha) + 1)]
        menos, igual = (sum(p[:-1]), p[-1]) if linha == int(linha) else (sum(p), 0.0)
        return (1 - menos - igual) / (1 - igual)
    lo, hi = 0.3, 9.0
    for _ in range(60):                              # total T com P(Poisson(T) > linha) = po
        mid = (lo + hi) / 2
        if p_mais(mid) < po:
            lo = mid
        else:
            hi = mid
    total = (lo + hi) / 2
    lo, hi = 0.02, 0.98
    for _ in range(50):                              # quota s da casa com P(casa) - P(fora) = dif
        s_ = (lo + hi) / 2
        ph, _, pa = _probs_1x2(total * s_, total * (1 - s_))
        if ph - pa < dif:
            lo = s_
        else:
            hi = s_
    s_ = (lo + hi) / 2
    return total * s_, total * (1 - s_)


def metricas(M):
    btts = M[1:, 1:].sum()
    raros = sum(M[s] for s in RAROS)
    return btts, raros


def completar(hist, liga, equipa, em_casa, hoje, atuais):
    """Completa os jogos de uma equipa promovida/despromovida com os da divisão vizinha.
    Os golos são reescalados pela razão entre as médias das duas ligas (marcados e sofridos)."""
    faltam = JOGOS_AMOSTRA - len(atuais)
    if faltam <= 0 or len(atuais) < MIN_JOGOS_LIGA:
        return atuais, None
    for viz in VIZINHAS.get(liga, []):
        hv = carregar(viz, hoje)
        if hv is None:
            continue
        nomes = set(hv.HomeTeam) | set(hv.AwayTeam)
        nome_v = equipa if equipa in nomes else None
        if nome_v is None:
            mini = {n: (normalizar_nome(n), viz, hv.Date.max()) for n in nomes}
            achado = encontrar_equipa(equipa, mini)
            nome_v = achado[1] if achado else None
        if nome_v is None:
            continue
        col = "HomeTeam" if em_casa else "AwayTeam"
        extra = hv[(hv[col] == nome_v) & (hv.Date < hoje)].tail(faltam).copy()
        if extra.empty:
            continue
        extra["FTHG"] = extra.FTHG * (hist.FTHG.mean() / hv.FTHG.mean())
        extra["FTAG"] = extra.FTAG * (hist.FTAG.mean() / hv.FTAG.mean())
        nome = NOMES_DIVISOES.get(viz, viz)
        return pd.concat([extra, atuais]), f"{equipa}: {len(atuais)} jogos na liga + {len(extra)} da {nome}"
    return atuais, None


def media_golos(golos):
    """Média de golos como na folha: 70% da média dos últimos 5 jogos + 30% da dos 5 anteriores. Com menos de 10 jogos,
    a folha divide na mesma por 5 (os jogos em falta contam como 0 golos); fica igual para os números baterem certo."""
    g = list(golos)[-JOGOS_AMOSTRA:]
    return PESO_RECENTES * sum(g[-5:]) / 5 + (1 - PESO_RECENTES) * sum(g[:-5]) / 5


def analisar(hist, casa, fora, hoje, normalizar=None, liga=None, odds=None):
    if normalizar is None:
        normalizar = NORMALIZAR
    h = hist[(hist.HomeTeam == casa) & (hist.Date < hoje)]
    a = hist[(hist.AwayTeam == fora) & (hist.Date < hoje)]
    notas = []
    if COMPLETAR_COM_DIVISAO_VIZINHA and liga and (len(h) < MIN_JOGOS or len(a) < MIN_JOGOS):
        if len(h) < MIN_JOGOS:
            h, nota = completar(hist, liga, casa, True, hoje, h)
            notas += ["Histórico completado — " + nota] if nota else []
        if len(a) < MIN_JOGOS:
            a, nota = completar(hist, liga, fora, False, hoje, a)
            notas += ["Histórico completado — " + nota] if nota else []
    minimo = MIN_JOGOS_MINIMO if 0 < MIN_JOGOS_MINIMO < MIN_JOGOS else MIN_JOGOS
    if len(h) < minimo or len(a) < minimo:
        return None
    if len(h) < MIN_JOGOS:
        notas.append(f"Amostra pequena — {casa}: {len(h)} jogos em casa")
    if len(a) < MIN_JOGOS:
        notas.append(f"Amostra pequena — {fora}: {len(a)} jogos fora")
    h10, a10 = h.tail(JOGOS_AMOSTRA), a.tail(JOGOS_AMOSTRA)
    lam_c, lam_f = golos_esperados(
        hist.FTHG.mean(), hist.FTAG.mean(),
        media_golos(h10.FTHG), media_golos(h10.FTAG),
        media_golos(a10.FTAG), media_golos(a10.FTHG),
    )
    freq = freq_historica(hist)
    M, beta = matriz(lam_c, lam_f, freq, normalizar)
    btts, raros = metricas(M)
    mercado = None
    lm = lambdas_mercado(odds) if odds is not None else None
    if lm:
        Mm, _ = matriz(lm[0], lm[1], freq, True)         # sempre normalizado (soma 100%)
        bm, rm = metricas(Mm)
        Pm = np.outer(pmf(lm[0]), pmf(lm[1]))
        rp = float(sum(Pm[a_, b_] for a_, b_ in RAROS))   # Poisson puro, igual ao do backtest (teste 3)
        mercado = {"lam_c": lm[0], "lam_f": lm[1], "btts": bm, "raros": rm, "raros_p": rp,
                   "p2gv": prob_2gv(lm[0], lm[1]), "p_lider": p_eventos(lm[0], lm[1])[1]}
    return {"lam_c": lam_c, "lam_f": lam_f, "beta": beta, "freq": freq, "mercado": mercado,
            "btts": btts, "raros": raros, "p2gv": prob_2gv(lam_c, lam_f),
            "p_lider": p_eventos(lam_c, lam_f)[1], "soma": M.sum(),
            "liga": (hist.FTHG.mean(), hist.FTAG.mean(), len(hist), hist.Date.min(), hist.Date.max()),
            "equipas": (media_golos(h10.FTHG), media_golos(h10.FTAG), media_golos(a10.FTAG), media_golos(a10.FTHG)),
            "h10": h10, "a10": a10, "notas": notas}


def analisar_so_mercado(odds):
    """Análise só com as odds, para jogos sem histórico no site (taças, Europa, promovidos). O filtro só usa o mercado."""
    lm = lambdas_mercado(odds)
    if lm is None:
        return None
    P = np.outer(pmf(lm[0]), pmf(lm[1]))
    btts, raros = metricas(P)
    m = {"lam_c": lm[0], "lam_f": lm[1], "btts": btts, "raros": raros, "raros_p": float(raros),
         "p2gv": prob_2gv(*lm), "p_lider": p_eventos(*lm)[1]}
    return dict(m, mercado=m, notas=[], so_mercado=True)


# ------------------- competições europeias (experimental) -------------------
RUIDO = {"fc", "cf", "afc", "sc", "ac", "as", "ss", "ssc", "rc", "cd", "ud", "sv", "fk", "sk",
         "bsc", "vfb", "vfl", "tsg", "club", "clube", "de", "calcio", "fotbal"}
ALIAS = {  # nome da API (normalizado) -> nome no football-data.co.uk
    "manchester city": "Man City", "manchester united": "Man United",
    "paris saint germain": "Paris SG", "atletico madrid": "Ath Madrid",
    "athletic": "Ath Bilbao", "athletic bilbao": "Ath Bilbao",
    "internazionale milano": "Inter", "internazionale": "Inter", "inter milan": "Inter",
    "bayern munchen": "Bayern Munich", "borussia monchengladbach": "M'gladbach",
    "eintracht frankfurt": "Ein Frankfurt", "sporting portugal": "Sp Lisbon", "sporting cp": "Sp Lisbon",
    "psv": "PSV Eindhoven", "wolverhampton wanderers": "Wolves", "nottingham forest": "Nott'm Forest",
    "olympique lyonnais": "Lyon", "stade brestois": "Brest",
    "royale union saint gilloise": "St. Gilloise", "union saint gilloise": "St. Gilloise",
}


def normalizar_nome(n):
    n = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode().lower()
    palavras = [p for p in re.sub(r"[^a-z0-9 ]", " ", n).split() if p not in RUIDO and not p.isdigit()]
    return " ".join(palavras)


def construir_indice(hoje):
    """Equipas de todas as ligas nacionais: nome -> (nome normalizado, liga, data do último jogo)."""
    indice = {}
    for cod in LIGAS:
        hist = carregar(cod, hoje)
        if hist is None:
            continue
        for nome in set(hist.HomeTeam) | set(hist.AwayTeam):
            ultima = hist[(hist.HomeTeam == nome) | (hist.AwayTeam == nome)].Date.max()
            if nome not in indice or ultima > indice[nome][2]:   # equipa promovida/despromovida: fica a liga atual
                indice[nome] = (normalizar_nome(nome), cod, ultima)
    return indice


def encontrar_equipa(nome_api, indice):
    n = normalizar_nome(nome_api)
    alvo = ALIAS.get(n)
    if alvo and alvo in indice:
        return indice[alvo][1], alvo
    for nome, (nn, cod, _) in indice.items():
        if nn == n:
            return cod, nome
    cand = []
    for nome, (nn, cod, _) in indice.items():
        if min(len(nn), len(n)) >= 4 and (f" {nn} " in f" {n} " or f" {n} " in f" {nn} "):
            cand.append((len(nn), nome, cod))
    if cand:
        _, nome, cod = max(cand)
        return cod, nome
    melhor = difflib.get_close_matches(n, [v[0] for v in indice.values()], n=1, cutoff=0.85)
    if melhor:
        for nome, (nn, cod, _) in indice.items():
            if nn == melhor[0]:
                return cod, nome
    return None


def analisar_europeu(hoje, casa, fora, indice, normalizar=None):
    """Jogo entre equipas de ligas diferentes: força de cada equipa relativa à média da sua liga,
    aplicada à média de referência dos dois campeonatos."""
    if normalizar is None:
        normalizar = NORMALIZAR
    ec, ef = encontrar_equipa(casa, indice), encontrar_equipa(fora, indice)
    if ec is None or ef is None:
        faltam = [n for n, e in ((casa, ec), (fora, ef)) if e is None]
        print("AVISO: sem dados para: " + ", ".join(faltam))
        return None
    (lig_c, nome_c), (lig_f, nome_f) = ec, ef
    hc, hf = carregar(lig_c, hoje), carregar(lig_f, hoje)
    h = hc[(hc.HomeTeam == nome_c) & (hc.Date < hoje)]
    a = hf[(hf.AwayTeam == nome_f) & (hf.Date < hoje)]
    if len(h) < MIN_JOGOS or len(a) < MIN_JOGOS:
        print(f"AVISO: poucos jogos para {casa} ({len(h)}) ou {fora} ({len(a)})")
        return None
    h10, a10 = h.tail(JOGOS_AMOSTRA), a.tail(JOGOS_AMOSTRA)
    lh_c, la_c = hc.FTHG.mean(), hc.FTAG.mean()      # médias da liga da casa (golos casa / golos fora)
    lh_f, la_f = hf.FTHG.mean(), hf.FTAG.mean()      # médias da liga do visitante
    ref_h, ref_a = (lh_c + lh_f) / 2, (la_c + la_f) / 2
    base_c = (h10.FTHG.mean() / lh_c) * (a10.FTHG.mean() / lh_f) * ref_h
    base_f = (a10.FTAG.mean() / la_f) * (h10.FTAG.mean() / la_c) * ref_a
    lam_c = base_c * (1 + FATOR_CASA)
    lam_f = max(base_c + base_f - lam_c, 0.05)
    fc, ff = freq_historica(hc), freq_historica(hf)
    freq = {s: (fc[s] + ff[s]) / 2 for s in BAIXOS}
    M, beta = matriz(lam_c, lam_f, freq, normalizar)
    btts, raros = metricas(M)
    return {"lam_c": lam_c, "lam_f": lam_f, "beta": beta, "freq": freq, "btts": btts, "raros": raros,
            "soma": M.sum(), "equipas_csv": (nome_c, lig_c, nome_f, lig_f)}


def fixtures_europeus(chave, hoje):
    jogos = []
    ate = hoje + pd.Timedelta(days=DIAS_A_FRENTE)
    for cod, nome in COMPETICOES_EUROPEIAS.items():
        try:
            r = requests.get(URL_API.format(cod=cod), headers={"X-Auth-Token": chave},
                             params={"dateFrom": f"{hoje:%Y-%m-%d}", "dateTo": f"{ate:%Y-%m-%d}"}, timeout=30)
        except requests.RequestException as e:
            print(f"AVISO: {nome} indisponível ({e})")
            continue
        if r.status_code != 200:
            print(f"AVISO: {nome} ({cod}) indisponível: HTTP {r.status_code}")
            continue
        for mj in r.json().get("matches", []):
            if mj.get("status") not in ("SCHEDULED", "TIMED"):
                continue
            c, f = (mj.get("homeTeam") or {}).get("name"), (mj.get("awayTeam") or {}).get("name")
            if c and f:
                jogos.append((cod, {"HomeTeam": c, "AwayTeam": f, "Time": mj.get("utcDate", "")[11:16] + " UTC"}))
    return jogos


def motivo_ignorado(hist, casa, fora, hoje):
    """Explica porque um jogo não foi analisado (histórico insuficiente ou nome diferente)."""
    h = hist[(hist.HomeTeam == casa) & (hist.Date < hoje)]
    a = hist[(hist.AwayTeam == fora) & (hist.Date < hoje)]
    partes = []
    limite = MIN_JOGOS_MINIMO if 0 < MIN_JOGOS_MINIMO < MIN_JOGOS else MIN_JOGOS
    if len(h) < limite:
        partes.append(f"{casa}: {len(h)} jogos em casa" if len(h) else f"{casa}: sem jogos no histórico (nome diferente?)")
    if len(a) < limite:
        partes.append(f"{fora}: {len(a)} jogos fora" if len(a) else f"{fora}: sem jogos no histórico (nome diferente?)")
    return "; ".join(partes) or "sem dados suficientes"


DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]


def nome_dia(d, hoje, curto=False):
    """HOJE / AMANHÃ + dia da semana e data. curto=True: 'HOJE 27/11'."""
    rel = {0: "HOJE", 1: "AMANHÃ"}.get((d.normalize() - hoje).days)
    if curto:
        return f"{rel} {d:%d/%m}" if rel else f"{d:%d/%m}"
    base = f"{DIAS_SEMANA[d.weekday()]} {d:%d/%m}"
    return f"{rel} ({base})" if rel else base


def registo_jogo(liga, j, r, hoje):
    mk = r.get("mercado") or {}
    d = j.get("Date")
    f = lambda v, n: round(v, n) if v != "" else ""
    return {"data_jogo": f"{d:%Y-%m-%d}" if pd.notna(d) else "", "hora": j.get("Time", ""), "liga": liga,
            "casa": j.HomeTeam, "fora": j.AwayTeam, "analisado_em": f"{hoje:%Y-%m-%d}",
            "entrou_filtro": "S" if cumpre(r) else "N",
            **{c: "" if r.get("so_mercado") else round(r[k], n) for c, k, n in       # números do modelo: só com histórico
               (("btts", "btts", 4), ("raros9", "raros", 4), ("p2gv", "p2gv", 4), ("lam_c", "lam_c", 3), ("lam_f", "lam_f", 3))},
            "m_lam_c": f(mk.get("lam_c", ""), 3), "m_lam_f": f(mk.get("lam_f", ""), 3),
            "m_btts": f(mk.get("btts", ""), 4), "m_raros9": f(mk.get("raros_p", ""), 4), "m_p2gv": f(mk.get("p2gv", ""), 4),
            "aviso": " | ".join(r.get("notas", []))}


def preencher_resultados(df, hoje):
    """Preenche o resultado final dos jogos já realizados (a partir dos ficheiros de resultados do site)."""
    pend = df[(df["resultado"] == "") & (df["data_jogo"] != "") & (df["data_jogo"] < f"{hoje:%Y-%m-%d}")]
    def marcar(i, g1, g2):
        df.at[i, "resultado"] = f"{g1}-{g2}"
        df.at[i, "btts_ocorreu"] = "S" if g1 > 0 and g2 > 0 else "N"
        df.at[i, "raros9_ocorreu"] = "S" if (g1, g2) in RAROS else "N"

    for liga in pend["liga"].unique():
        if liga in TACAS_EUROPA:                     # resultados da ESPN, aos 90 minutos
            from analise_semanal import eventos_espn
            from marcador import ligar
            cache = {}
            for i, row in pend[pend["liga"] == liga].iterrows():
                ev = ligar(row["casa"], row["fora"], eventos_espn(TACAS_EUROPA[liga][0], row["data_jogo"], cache))
                if ev and ev["terminado"] and pd.notna(ev["gc"]) and pd.notna(ev["gf"]):
                    marcar(i, int(ev["gc"]), int(ev["gf"]))
            continue
        hist = carregar(liga, hoje)
        if hist is None:
            continue
        for i, row in pend[pend["liga"] == liga].iterrows():
            m_ = hist[(hist.HomeTeam == row["casa"]) & (hist.AwayTeam == row["fora"])
                      & (hist.Date == pd.Timestamp(row["data_jogo"]))]
            if len(m_):
                marcar(i, int(m_.FTHG.iloc[0]), int(m_.FTAG.iloc[0]))
    return df


def guardar_historico(registos, hoje):
    """Junta os jogos analisados a historico_jogos.csv (sem duplicar) e preenche resultados já conhecidos."""
    try:
        antigo = pd.read_csv(FICHEIRO_HISTORICO, dtype=str, keep_default_na=False)
    except (OSError, ValueError):
        antigo = pd.DataFrame(columns=COLUNAS_HISTORICO)
    for c in COLUNAS_HISTORICO:
        if c not in antigo.columns:
            antigo[c] = ""
    antigo = antigo[COLUNAS_HISTORICO]
    novo = pd.DataFrame(registos, columns=COLUNAS_HISTORICO).fillna("").astype(str)
    chave = ["data_jogo", "casa", "fora"]
    com_resultado = set(map(tuple, antigo.loc[antigo["resultado"] != "", chave].values))
    novo = novo[[tuple(x) not in com_resultado for x in novo[chave].values]]       # não mexer em jogos já fechados
    atualizar = set(map(tuple, novo[chave].values))
    antigo = antigo[[tuple(x) not in atualizar for x in antigo[chave].values]]     # previsão mais recente substitui a anterior
    df = pd.concat([antigo, novo], ignore_index=True).sort_values(["data_jogo", "hora", "liga"], kind="stable")
    df = preencher_resultados(df.reset_index(drop=True), hoje)
    df.to_csv(FICHEIRO_HISTORICO, index=False, encoding="utf-8")


def metrica_filtro():
    """(campo, limiar, limiar da ⭐) da probabilidade usada no filtro e mostrada em destaque nos alertas."""
    if MODO_FILTRO == "mercado_lider":
        return "p_lider", LIM_MERCADO_LIDER, LIM_ESTRELA_LIDER
    return "p2gv", LIM_MERCADO_P2GV, LIM_ESTRELA_P2GV


NOMES_ESCOLHA = {"ambos": "🟢 ODDS + FOLHA · ", "odds": "🔵 ODDS · ", "folha": "⚪ FOLHA · "}


def com_folha():
    """Modos em que o alerta mostra os números da folha."""
    return MODO_FILTRO in ("folha", "ambos")


def escolha(r):
    """Quem sugere o jogo: "odds", "folha", "ambos" ou "". Sem histórico (taças, Europa) só contam as odds."""
    mk = r.get("mercado")
    o = bool(mk) and mk["p_lider"] >= LIM_MERCADO_LIDER
    f = not r.get("so_mercado") and r["btts"] >= LIM_BTTS and r["raros"] >= LIM_RAROS
    return "ambos" if o and f else "odds" if o else "folha" if f else ""


def cumpre(r):
    if MODO_FILTRO == "ambos":
        return bool(escolha(r))
    if MODO_FILTRO in ("mercado_lider", "mercado_2gv"):
        mk = r.get("mercado")
        campo, lim, _ = metrica_filtro()
        return bool(mk) and mk[campo] >= lim                         # sem odds no ficheiro = não entra
    if MODO_FILTRO == "mercado":
        mk = r.get("mercado")
        return bool(mk) and mk["raros_p"] >= LIM_MERCADO_RAROS
    ok_b, ok_r = r["btts"] >= LIM_BTTS, r["raros"] >= LIM_RAROS
    return (ok_b and ok_r) if EXIGIR_AMBOS else (ok_b or ok_r)


def por_pouco(r):
    """Rés-vés da folha: cumpre o 2GV e o BTTS fica entre LIM_BTTS_PERTO e LIM_BTTS (e as odds não sugerem o jogo)."""
    if MODO_FILTRO == "ambos" and (r.get("so_mercado") or escolha(r)):
        return False
    return com_folha() and r["raros"] >= LIM_RAROS and LIM_BTTS_PERTO <= r["btts"] < LIM_BTTS


def odd(p):
    return 1 / p if p > 0 else float("inf")


def ultima_atualizacao_ficheiro():
    """Hora (Reino Unido) a que o football-data.co.uk carregou o fixtures.csv, lida da página de jogos."""
    for _ in range(3):
        try:
            r = requests.get(URL_PAGINA_JOGOS, timeout=45)
            if r.status_code == 200:
                m_ = re.search(r"Latest fixtures uploaded:\s*(\d{2}/\d{2}/\d{2})\s+(\d{2}:\d{2})", r.text)
                if m_:
                    t = pd.to_datetime(f"{m_.group(1)} {m_.group(2)}", format="%d/%m/%y %H:%M")
                    return t.tz_localize("Europe/London", ambiguous=True, nonexistent="shift_forward")
                return None
        except requests.RequestException as e:
            print(f"AVISO: {type(e).__name__} ao ler a hora de atualização")
        time.sleep(5)
    return None


def ler_estado():
    try:
        with open(FICHEIRO_ESTADO, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def guardar_estado(estado):
    with open(FICHEIRO_ESTADO, "w", encoding="utf-8") as f:
        json.dump(estado, f, indent=1)


def registar_upload(estado, upload):
    """Guarda a atualização no histórico (usado para aprender os dias de atualização do site)."""
    hist = estado.setdefault("historico_uploads", list(SEMENTE_UPLOADS))
    if upload.isoformat() not in hist:
        hist.append(upload.isoformat())
    estado["historico_uploads"] = hist[-20:]
    estado["ultimo_upload"] = upload.isoformat()


def decidir_envio(agora, upload, estado):
    """Decide se esta execução agendada deve enviar o alerta. Devolve (enviar, só se houver jogos novos, motivo)."""
    ja_enviado = estado.get("ultimo_envio") == f"{agora:%Y-%m-%d}"
    if not ja_enviado:
        if f"{agora:%H:%M}" >= HORA_ALERTA_DIARIO:
            return True, False, "alerta diário"
        return False, False, f"a aguardar as {HORA_ALERTA_DIARIO} (UK)"
    if upload is not None and estado.get("ultimo_upload") != upload.isoformat() and upload.date() == agora.date():
        if agora >= upload + pd.Timedelta(minutes=ATRASO_APOS_ATUALIZACAO_MIN):
            return True, True, f"site atualizado às {upload:%H:%M} (UK)"
        return False, False, f"site atualizado às {upload:%H:%M} (UK); a aguardar {ATRASO_APOS_ATUALIZACAO_MIN} min"
    return False, False, "já enviado hoje"


def esperar_pela_hora():
    """Se faltarem até ESPERA_MAX_MIN minutos para a HORA_ALERTA_DIARIO, espera por ela."""
    agora = pd.Timestamp.now(tz="Europe/London")
    falta = (pd.Timestamp(f"{agora:%Y-%m-%d} {HORA_ALERTA_DIARIO}", tz="Europe/London") - agora).total_seconds()
    if 0 < falta <= ESPERA_MAX_MIN * 60:
        print(f"[auto] À espera das {HORA_ALERTA_DIARIO} ({falta / 60:.0f} min)", flush=True)
        time.sleep(falta + 1)


def enviar_telegram(texto):
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise SystemExit("ERRO: TELEGRAM_TOKEN / TELEGRAM_CHAT_ID não definidos (verifica os segredos no GitHub).")
    bloco = ""
    for linha in texto.split("\n") + [None]:
        if linha is None or len(bloco) + len(linha) > 3800:
            if bloco:
                r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                  json={"chat_id": chat, "text": bloco}, timeout=30)
                if not r.ok:
                    raise SystemExit(f"ERRO do Telegram ({r.status_code}): {r.text}")
                print("Mensagem enviada para o Telegram.")
            bloco = ""
        if linha is not None:
            bloco += linha + "\n"


def simular(liga, casa, fora, hoje):
    hist = carregar(liga, hoje)
    if hist is None:
        print("Não consegui descarregar os dados da liga.")
        return
    for norm in (False, True):
        r = analisar(hist, casa, fora, hoje, normalizar=norm, liga=liga)
        if r is None:
            print(f"Jogo ignorado: {motivo_ignorado(hist, casa, fora, hoje)} (mínimo {MIN_JOGOS_MINIMO if 0 < MIN_JOGOS_MINIMO < MIN_JOGOS else MIN_JOGOS} jogos).")
            return
        if not norm:
            for nota in r["notas"]:
                print(f"AVISO -> {nota}")
            lc, lf, n, d0, d1 = r["liga"]
            cm, cs, fm, fs = r["equipas"]
            print(f"\nLiga: {n} jogos ({d0:%d/%m/%Y} a {d1:%d/%m/%Y}) | média golos casa {lc:.2f}, fora {lf:.2f}")
            print(f"{casa} em casa (últimos {len(r['h10'])}): marcados {cm:.2f}, sofridos {cs:.2f}")
            print(r["h10"].assign(Date=r["h10"].Date.dt.strftime("%d/%m/%Y")).to_string(index=False, header=False))
            print(f"{fora} fora (últimos {len(r['a10'])}): marcados {fm:.2f}, sofridos {fs:.2f}")
            print(r["a10"].assign(Date=r["a10"].Date.dt.strftime("%d/%m/%Y")).to_string(index=False, header=False))
        print(f"\n--- {'NORMALIZADO (β automático)' if norm else 'SEM normalizar (β=1, como na folha)'} ---")
        print(f"Golos esperados: {r['lam_c']:.2f} - {r['lam_f']:.2f} | β={r['beta']:.3f} | soma da matriz={r['soma']:.2%}")
        print("Frequências 0-0/1-0/0-1/1-1:", {f"{k[0]}-{k[1]}": f"{v:.2%}" for k, v in r["freq"].items()})
        print(f"BTTS={r['btts']:.1%}  Raros={r['raros']:.2%}  2GV real={r['p2gv']:.1%}  Líder não ganha={r['p_lider']:.1%}")


def simular_euro(casa, fora, hoje):
    indice = construir_indice(hoje)
    for norm in (False, True):
        r = analisar_europeu(hoje, casa, fora, indice, normalizar=norm)
        if r is None:
            return
        nc, lc, nf, lf = r["equipas_csv"]
        if not norm:
            print(f"\n{casa} -> {nc} ({lc}) | {fora} -> {nf} ({lf})")
        print(f"\n--- {'NORMALIZADO (β automático)' if norm else 'SEM normalizar (β=1, como na folha)'} ---")
        print(f"Golos esperados: {r['lam_c']:.2f} - {r['lam_f']:.2f} | β={r['beta']:.3f} | soma={r['soma']:.2%}")
        print(f"BTTS={r['btts']:.1%}  Raros={r['raros']:.2%}")


# ------------------------------ alerta em imagem ------------------------------
_CACHE_H2H = {}


def historico_h2h(liga, hoje, epocas=H2H_EPOCAS):
    """Jogos de várias épocas de uma liga (para os confrontos diretos). Uma época que falhe é ignorada."""
    chave = (liga, hoje, epocas)
    if chave not in _CACHE_H2H:
        def uma(recuo):
            try:
                df = ler_csv(URL_LIGA.format(epoca=codigo_epoca(hoje, recuo), liga=liga), tentativas=2, timeout=30)
                return _limpar(df) if df is not None else None
            except Exception:
                return None
        with ThreadPoolExecutor(4) as ex:
            partes = [p for p in ex.map(uma, range(epocas)) if p is not None]
        _CACHE_H2H[chave] = pd.concat(partes, ignore_index=True) if partes else None
    return _CACHE_H2H[chave]


def h2h_jogos(liga, casa, fora, hoje, n=2):
    """Últimos n jogos entre as duas equipas: [(data, casa, golos_casa, golos_fora, fora)], do mais recente para o mais antigo."""
    try:
        df = historico_h2h(liga, hoje)
        if df is None:
            return []
        m = df[(((df.HomeTeam == casa) & (df.AwayTeam == fora)) | ((df.HomeTeam == fora) & (df.AwayTeam == casa)))
               & (df.Date < hoje)].sort_values("Date", ascending=False).drop_duplicates(["Date", "HomeTeam", "AwayTeam"]).head(n)
        return [(r.Date, r.HomeTeam, int(r.FTHG), int(r.FTAG), r.AwayTeam) for r in m.itertuples()]
    except Exception as e:
        print(f"AVISO: H2H {casa}-{fora}: {type(e).__name__}: {e}")
        return []


def dados_cartao(liga, j, r, d, hoje):
    """Dados de um jogo para o cartão: usa os números do mercado (os do filtro) e, sem odds, os do modelo."""
    mk = r.get("mercado")
    f = mk if mk else r
    campo, _, lim_estrela = metrica_filtro()
    espn = isinstance(j.get("odds_espn"), tuple)
    folha = com_folha()
    if folha:
        f = r
    extra = {"h2h_txt": "não disponível nesta competição"} if liga in TACAS_EUROPA else {
        "h2h": h2h_jogos(liga, j.HomeTeam, j.AwayTeam, hoje), "h2h_epocas": H2H_EPOCAS}
    return {"espn": espn, "liga": nome_liga(liga) + (" · ESPN" if espn else ""), "liga_cod": liga, "data": f"{d:%Y-%m-%d}" if d is not None else "",
            "hora": str(j.get("Time", "")), "casa": j.HomeTeam, "fora": j.AwayTeam,
            "prob": f["raros"] if folha else f[campo], "p_odds": mk["p_lider"] if mk else None, "folha": folha,
            "escolha": escolha(r) if MODO_FILTRO == "ambos" else "",
            "perto": por_pouco(r), "so_odds": bool(r.get("so_mercado")), "btts": f["btts"], "lam_c": f["lam_c"], "lam_f": f["lam_f"],
            "estrela": not folha and bool(mk and mk[campo] >= lim_estrela), "aviso": bool(r.get("notas")), **extra}


def enviar_foto(png, legenda=""):
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise RuntimeError("TELEGRAM_TOKEN / TELEGRAM_CHAT_ID não definidos")
    r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto", data={"chat_id": chat, "caption": legenda[:1000]},
                      files={"photo": ("alertas.png", png, "image/png")}, timeout=90)
    if not r.ok:
        raise RuntimeError(f"Telegram sendPhoto {r.status_code}: {r.text[:200]}")
    print("Imagem enviada para o Telegram.")


def enviar_imagens(dias_alertas, vazios, outros, hoje, so_guardar):
    """Uma imagem por dia (várias se houver mais de 10 jogos). Devolve True se tudo foi gerado e enviado/guardado."""
    import cartao_alertas
    if outros:
        raise ValueError("há jogos sem data; envio em texto")
    _, lim, lim_estrela = metrica_filtro()
    if MODO_FILTRO == "ambos":
        subtitulo = f"Odds: ≥ {LIM_MERCADO_LIDER * 100:g}% · Folha: 2GV ≥ {LIM_RAROS * 100:g}% e BTTS ≥ {LIM_BTTS * 100:g}%"
    elif MODO_FILTRO == "folha":
        subtitulo = f"Modelo da folha · 2GV ≥ {LIM_RAROS * 100:g}% e BTTS ≥ {LIM_BTTS * 100:g}%"
    elif MODO_FILTRO == "mercado_lider":
        subtitulo = f"Os mais prováveis primeiro · equipa a +2 que não ganha · ⭐ = {lim * 100:g}% ou mais".replace(".", ",")
    elif MODO_FILTRO == "mercado_2gv":
        subtitulo = f"Os mais prováveis primeiro · 2GV pelo mercado · ⭐ = {lim_estrela * 100:g}% ou mais".replace(".", ",")
    else:
        subtitulo = "Jogos que cumprem os critérios do filtro"
    pl = lambda n: f"{n} jogo" if n == 1 else f"{n} jogos"
    pronto = []
    for d, lista, n_an in dias_alertas:
        cartoes = [dados_cartao(liga, j, r, d, hoje) for liga, j, r in lista]
        paginas = cartao_alertas.gerar_paginas(cartoes, d, subtitulo, lim_estrela)
        n_f = sum(cumpre(r) for _, _, r in lista)
        legenda = (f"📅 {nome_dia(d, hoje)}: {'o mais provável' if len(lista) == 1 else f'os {len(lista)} mais prováveis'} "
                   f"de {pl(n_an)}, {n_f} com {lim * 100:g}% ou mais.")
        if MODO_FILTRO == "folha":
            n_p = len(lista) - n_f
            legenda = (f"📅 {nome_dia(d, hoje)}: {pl(n_an)} analisado{'' if n_an == 1 else 's'}, {n_f} no filtro"
                       + (f" e {n_p} rés-vés" if n_p else "") + ".")
        if MODO_FILTRO == "ambos":
            q = [escolha(r) for _, _, r in lista]
            partes = [f"{q.count(k)} {t}" for k, t in (("ambos", "pelas duas"), ("odds", "só pelas odds"), ("folha", "só pela folha"), ("", "rés-vés")) if q.count(k)]
            legenda = f"📅 {nome_dia(d, hoje)}: {pl(n_an)} analisado{'' if n_an == 1 else 's'} · sugeridos: {', '.join(partes)}."
        for i, png in enumerate(paginas, 1):
            pronto.append((d, i, len(paginas), png, legenda if i == 1 else f"{legenda} ({i}/{len(paginas)})"))
    for d, i, n, png, legenda in pronto:
        if so_guardar:
            nome = f"alertas_{d:%Y-%m-%d}" + (f"_{i}" if n > 1 else "") + ".png"
            open(nome, "wb").write(png)
            print(f"Imagem guardada: {nome}")
        else:
            enviar_foto(png, legenda)
    if vazios and not so_guardar:
        enviar_telegram("\n".join(v.strip() for v in vazios))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--simular", nargs=3, metavar=("LIGA", "CASA", "FORA"))
    ap.add_argument("--simular-euro", nargs=2, metavar=("CASA", "FORA"))
    ap.add_argument("--auto", action="store_true")
    ap.add_argument("--sem-telegram", action="store_true")
    args = ap.parse_args()
    if args.auto:
        esperar_pela_hora()
    hoje = pd.Timestamp(date.today())

    estado, upload, so_novos = {}, None, False
    if args.auto:
        agora = pd.Timestamp.now(tz="Europe/London")
        upload = ultima_atualizacao_ficheiro()
        estado = ler_estado()
        if upload is not None and estado.get("ultimo_upload") != upload.isoformat() and upload.date() < agora.date():
            registar_upload(estado, upload)       # atualização de um dia anterior: só aprende, não envia
        enviar, so_novos, motivo = decidir_envio(agora, upload, estado)
        print(f"[auto] {agora:%d/%m %H:%M} (UK) | ficheiro: {upload.strftime('%d/%m %H:%M') if upload is not None else 'desconhecido'} | {motivo}")
        if not enviar:
            return

    if args.simular:
        simular(*args.simular, hoje)
        return
    if args.simular_euro:
        simular_euro(*args.simular_euro, hoje)
        return

    fx = ler_csv(URL_FIXTURES)
    if fx is None:
        print("AVISO: não consegui descarregar o fixtures.csv; uso só os jogos e as odds da ESPN.")
        fx = pd.DataFrame(columns=["Div", "Date", "Time", "HomeTeam", "AwayTeam"])
    fx["Date"] = pd.to_datetime(fx["Date"], dayfirst=True, errors="coerce")
    datas_fx = fx[fx.Div.isin(LIGAS)].Date.dropna()      # datas que o ficheiro de jogos contém
    if len(datas_fx):
        print(f"fixtures.csv: jogos de {datas_fx.min():%d/%m/%Y} a {datas_fx.max():%d/%m/%Y}")
    fx = fx[(fx.Date >= hoje) & (fx.Date <= hoje + pd.Timedelta(days=DIAS_A_FRENTE))]
    fx = fx[fx.Div.isin(LIGAS)]
    n_site = len(fx)
    try:
        lista = odds_espn.jogos([*LIGAS, *TACAS_EUROPA], hoje, DIAS_A_FRENTE)
        fx = odds_espn.juntar(fx, lista, lambda r: lambdas_mercado(r) is not None)
        print(f"Jogos de hoje e amanhã: {n_site} do site, {len(fx) - n_site} só da ESPN.")
    except Exception as e:          # sem ESPN, o alerta segue com os jogos do site
        print(f"AVISO: não consegui ler os jogos da ESPN ({type(e).__name__}: {e}).")

    jogos_por_liga = {liga: fx[fx.Div == liga] for liga in fx.Div.unique()}

    # ligas extra (MLS, Brasileirão)
    fxe = ler_csv(URL_FIXTURES_EXTRA) if LIGAS_EXTRA else None
    if LIGAS_EXTRA and fxe is None:
        print("AVISO: não consegui descarregar o new_league_fixtures.csv (MLS/Brasileirão ignoradas).")
    elif fxe is not None:
        fxe = fxe.rename(columns={"Home": "HomeTeam", "Away": "AwayTeam"})
        fxe["Date"] = pd.to_datetime(fxe["Date"], dayfirst=True, errors="coerce")
        fxe = fxe[(fxe.Date >= hoje) & (fxe.Date <= hoje + pd.Timedelta(days=DIAS_A_FRENTE))]
        for cod, cfg in LIGAS_EXTRA.items():
            sub = fxe[(fxe.Country == cfg["pais"]) & (fxe.League == cfg["liga"])]
            if len(sub):
                jogos_por_liga[cod] = sub

    alertas, analisados, por_dia, ignorados, registos = [], 0, {}, [], []
    avaliados = []          # todos os jogos com probabilidade, para os TOP_DIA de hoje
    for liga, jogos in jogos_por_liga.items():
        hist = None if liga in TACAS_EUROPA else carregar(liga, hoje)
        if hist is None and liga not in TACAS_EUROPA:
            print(f"AVISO: sem histórico para {liga}; uso só as odds.")
        nomes = set() if hist is None else set(hist.HomeTeam) | set(hist.AwayTeam)
        for _, j in jogos.iterrows():
            if bool(j.get("so_espn", False)) and nomes:
                c_, f_ = odds_espn.nome_no_site(j.HomeTeam, nomes), odds_espn.nome_no_site(j.AwayTeam, nomes)
                if c_ != f_:
                    j["HomeTeam"], j["AwayTeam"] = c_, f_
            r = analisar(hist, j.HomeTeam, j.AwayTeam, hoje, liga=liga, odds=j) if hist is not None else None
            r = r or analisar_so_mercado(j)
            if r is None:
                ignorados.append((j, "sem odds" if hist is None else motivo_ignorado(hist, j.HomeTeam, j.AwayTeam, hoje)))
                continue
            registos.append(registo_jogo(liga, j, r, hoje))
            if MODO_FILTRO not in ("modelo", "folha", "ambos") and not r.get("mercado"):      # o filtro só usa as odds: sem elas, o jogo não foi avaliado
                ignorados.append((j, "ainda sem odds"))
                continue
            analisados += 1
            d = j.get("Date")
            if pd.notna(d):
                por_dia[d.normalize()] = por_dia.get(d.normalize(), 0) + 1
            avaliados.append((liga, j, r))
            if cumpre(r):
                alertas.append((liga, j, r))

    # competições europeias (precisa da chave da API; se não existir, é ignorada)
    chave = os.environ.get("FOOTBALL_DATA_API_KEY")
    if chave:
        europeus = fixtures_europeus(chave, hoje)
        if europeus:
            indice = construir_indice(hoje)
            for cod, j in europeus:
                r = analisar_europeu(hoje, j["HomeTeam"], j["AwayTeam"], indice)
                if r is None:
                    continue
                analisados += 1
                if cumpre(r):
                    alertas.append((cod, pd.Series(j), r))

    # resumo por dia: jogos no ficheiro, analisados e que entraram no filtro
    pl = lambda n: f"{n} jogo" if n == 1 else f"{n} jogos"
    no_ficheiro = fx.groupby(fx.Date.dt.normalize()).size()
    linhas = [f"⚽ Alertas {hoje:%d/%m/%Y} — {pl(analisados)} analisado{'' if analisados == 1 else 's'}, {len(alertas)} no filtro",
              (f"Critério (folha): 2GV ≥ {LIM_RAROS:.0%} e BTTS ≥ {LIM_BTTS:.0%} (rés-vés: BTTS ≥ {LIM_BTTS_PERTO:.0%})"
               if MODO_FILTRO == "folha" else
               f"Critérios: ODDS ≥ {LIM_MERCADO_LIDER:.0%} · FOLHA 2GV ≥ {LIM_RAROS:.0%} e BTTS ≥ {LIM_BTTS:.0%} (rés-vés: BTTS ≥ {LIM_BTTS_PERTO:.0%})"
               if MODO_FILTRO == "ambos" else
               f"Critério: equipa a +2 que não acaba a ganhar, pelo mercado ≥ {LIM_MERCADO_LIDER:.1%} (⭐ = ≥ {LIM_ESTRELA_LIDER:.1%})"
               if MODO_FILTRO == "mercado_lider" else
               f"Critério: 2GV real pelo mercado ≥ {LIM_MERCADO_P2GV:.1%} (⭐ = ≥ {LIM_ESTRELA_P2GV:.0%})" if MODO_FILTRO == "mercado_2gv" else
               f"Critério: probabilidade de resultados raros pelo mercado ≥ {LIM_MERCADO_RAROS:.0%}"
               if MODO_FILTRO == "mercado" else
               f"Critérios: BTTS ≥ {LIM_BTTS:.0%} {'e' if EXIGIR_AMBOS else 'ou'} raros ≥ {LIM_RAROS:.0%}")]

    def bloco_jogo(liga, j, r, d):
        etiqueta = f"{nome_dia(d, hoje, curto=True)} " if d is not None else ""
        fonte = " · odds ESPN" if isinstance(j.get("odds_espn"), tuple) else ""
        mk0 = r.get("mercado")
        campo, _, lim_estrela = metrica_filtro()
        estrela = NOMES_ESCOLHA[escolha(r)] if MODO_FILTRO == "ambos" and escolha(r) else "⭐ " if not com_folha() and mk0 and mk0[campo] >= lim_estrela else "🟡 Rés-vés · " if por_pouco(r) else ""
        bloco = (f"\n{estrela}{nome_liga(liga)}{fonte} — {etiqueta}{j.get('Time', '')}\n{j.HomeTeam} vs {j.AwayTeam}\n"
                 f"BTTS {r['btts']:.1%} (odd {odd(r['btts']):.2f}) | "
                 f"Resultados raros {r['raros']:.1%} (odd {odd(r['raros']):.2f})")
        if r.get("p2gv"):
            bloco += f"\n2GV real (modelo) {r['p2gv']:.1%} (odd {odd(r['p2gv']):.2f})"
        bloco += f"\nGolos esperados {r['lam_c']:.2f} - {r['lam_f']:.2f}"
        mk = r.get("mercado")
        if mk:
            bloco += (f"\n📈 Mercado: golos {mk['lam_c']:.2f} - {mk['lam_f']:.2f} | BTTS {mk['btts']:.1%} | "
                      f"raros {mk['raros_p']:.1%} | 2GV {mk['p2gv']:.1%} | líder não ganha {mk['p_lider']:.1%} (odd {odd(mk['p_lider']):.2f})")
        if r.get("notas"):
            bloco += "\n⚠️ " + " | ".join(r["notas"])
        return bloco

    vazios, dias_alertas = [], []
    # nos dois métodos: primeiro os sugeridos por ambos, depois os das odds, os da folha e os rés-vés
    prob = lambda x: ({"ambos": 6, "odds": 4, "folha": 2, "": 0}[escolha(x[2])] + (x[2]["mercado"]["p_lider"] if escolha(x[2]) in ("ambos", "odds") else x[2]["raros"])
                      if MODO_FILTRO == "ambos" else x[2]["raros"] - por_pouco(x[2])) if com_folha() else (x[2].get("mercado") or {}).get(metrica_filtro()[0], 0)
    ordem = lambda x: (-prob(x), str(x[1].get("Time", "")) or "99:99")       # do mais para o menos provável
    for k in range(DIAS_A_FRENTE + 1):
        d = hoje + pd.Timedelta(days=k)
        n_fx, n_an = int(no_ficheiro.get(d, 0)), por_dia.get(d, 0)
        lista = sorted([a_ for a_ in alertas if a_[1].get("Date") == d], key=ordem)
        n_filtro = len(lista)
        if k == 0 and n_filtro < TOP_DIA and MODO_FILTRO in ("mercado_lider", "mercado_2gv"):
            lista = sorted([a_ for a_ in avaliados if a_[1].get("Date") == d], key=ordem)[:TOP_DIA]
        n_perto = 0
        if com_folha():
            perto = [a_ for a_ in avaliados if a_[1].get("Date") == d and por_pouco(a_[2])]
            lista, n_perto = sorted(lista + perto, key=ordem), len(perto)
        titulo = f"\n📅 {nome_dia(d, hoje)}:"
        if n_fx == 0:
            linhas.append(f"{titulo} sem jogos nas competições seguidas.")
        elif n_an == 0:
            linhas.append(f"{titulo} {pl(n_fx)}, nenhum analisado (ainda sem odds).")
        elif not lista:
            linhas.append(f"{titulo} {pl(n_an)} analisado{'' if n_an == 1 else 's'}, nenhum entrou no filtro.")
        else:
            linhas.append(f"{titulo} {pl(n_an)} analisado{'' if n_an == 1 else 's'}, {'1 entrou' if n_filtro == 1 else f'{n_filtro} entraram'} no filtro."
                          + (f" Os {len(lista)} mais prováveis:" if not n_perto and len(lista) > n_filtro and len(lista) > 1 else "")
                          + (f" Rés-vés: {n_perto}." if n_perto else ""))
            linhas += [bloco_jogo(liga, j, r, d) for liga, j, r in lista]
        if lista:
            dias_alertas.append((d, lista, n_an))
        else:
            vazios.append(linhas[-1])
    outros = sorted([a_ for a_ in alertas if pd.isna(a_[1].get("Date"))], key=ordem)
    if outros:
        linhas.append("\n📅 Data desconhecida:")
        linhas += [bloco_jogo(liga, j, r, None) for liga, j, r in outros]
    texto = "\n".join(linhas)

    try:
        guardar_historico(registos, hoje)
    except Exception as e:        # o histórico nunca pode impedir o envio do alerta
        print(f"AVISO: não consegui guardar o histórico de jogos ({type(e).__name__}: {e})")

    for j, motivo in ignorados:      # só no registo do workflow; não vai para o alerta
        print(f"IGNORADO: {j.HomeTeam} vs {j.AwayTeam} ({motivo})")

    if len(datas_fx):
        texto += f"\n\nℹ️ O ficheiro de jogos tem datas de {datas_fx.min():%d/%m} a {datas_fx.max():%d/%m}."

    print(texto)
    chaves = [f"{j.Date:%Y-%m-%d}|{j.HomeTeam}|{j.AwayTeam}" for _, j, _ in alertas if pd.notna(j.get("Date"))]
    avisados = estado.get("avisados", [])
    enviar = not so_novos or any(k not in avisados for k in chaves)
    if not enviar:
        print("[auto] O site atualizou, mas não há jogos novos no filtro: não envio.")
    enviado_img = False
    if enviar and dias_alertas and not outros and FORMATO_ALERTA in ("imagem", "ambos"):
        try:
            enviado_img = enviar_imagens(dias_alertas, vazios, outros, hoje, args.sem_telegram)
        except Exception as e:           # a imagem nunca pode impedir o alerta: se falhar, vai o texto
            print(f"AVISO: não consegui gerar/enviar a imagem ({type(e).__name__}: {e}); envio o texto.")
    if enviar and not args.sem_telegram and (dias_alertas or outros or ENVIAR_SE_VAZIO) and (not enviado_img or FORMATO_ALERTA == "ambos"):
        enviar_telegram(texto)
    if args.auto:
        if upload is not None:
            registar_upload(estado, upload)
        estado["ultimo_envio"] = f"{agora:%Y-%m-%d}"
        estado["avisados"] = sorted({k for k in avisados if k[:10] >= f"{hoje:%Y-%m-%d}"} | set(chaves))
        guardar_estado(estado)


if __name__ == "__main__":
    main()

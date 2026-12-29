#!/usr/bin/env python3
"""
Marcadores de TODOS os jogos de hoje: para cada equipa, os 2 jogadores de quem ela mais depende para marcar.

Inclui também a Liga dos Campeões, a Liga Europa e a Liga Conferência: os jogos e as odds (DraftKings) vêm da
ESPN e os números de cada jogador vêm do campeonato nacional da equipa.

Usa os mesmos dados e cálculos do marcador.py (golos esperados das odds do fixtures.csv do football-data.co.uk e
golos/remates à baliza dos jogadores na ESPN), mas mostra todos os jogos de hoje, sem critérios, e não mexe no
registo da estratégia (registo_marcador.csv).

Para cada jogador:
  - quando a equipa marca, é ele em X% dos golos  (quota do jogador nos golos da equipa)
  - marcar no jogo: probabilidade de marcar pelo menos 1 golo (assume que é titular e joga o jogo todo)
  - 1.º golo do jogo: probabilidade de marcar o primeiro golo do jogo

O relatório é enviado por EMAIL (não vai para o Telegram). Precisa de 3 segredos no GitHub:
  EMAIL_REMETENTE  conta Gmail que envia (ex.: o teu próprio Gmail)
  EMAIL_PASSWORD   "palavra-passe de app" do Gmail (16 letras; não é a palavra-passe normal)
  EMAIL_DESTINO    endereço que recebe (pode ser o mesmo; vários separados por vírgulas)

Uso:
  python marcadores_hoje.py              # envia o relatório por email
  python marcadores_hoje.py --sem-envio  # só mostra no ecrã
  python marcadores_hoje.py --telegram   # envia para o Telegram em vez do email
"""
import argparse
import os
import smtplib
from email.message import EmailMessage
from datetime import datetime, timezone
from math import exp
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from alertas_futebol import URL_FIXTURES, enviar_telegram, lambdas_mercado, ler_csv

SMTP_SERVIDOR, SMTP_PORTA = "smtp.gmail.com", 465     # Gmail (ligação segura SSL)
from marcador import ESPN, LIGAS_MARCADOR, get_json, jogos_espn, ligar, num, pct, plantel, prob_primeiro, quotas

# ============================ CONFIGURAÇÃO ============================
LIGAS = dict(LIGAS_MARCADOR, **{       # as 7 ligas do marcador.py + estas
    "T1": ("tur.1", "Süper Lig"), "D2": ("ger.2", "2. Bundesliga"), "B1": ("bel.1", "Liga Belga"),
    "SC0": ("sco.1", "Scottish Premiership"), "G1": ("gre.1", "Super League Grécia"),
})
TOP_POR_EQUIPA = 2                     # jogadores mostrados por equipa
# Competições europeias (não estão no fixtures.csv): jogos e odds (DraftKings) vêm da ESPN; os números dos
# jogadores vêm do campeonato nacional de cada equipa, que tem muitos mais jogos do que a competição europeia.
COMPETICOES_UEFA = {"uefa.champions": "Liga dos Campeões", "uefa.europa": "Liga Europa",
                    "uefa.europa.conf": "Liga Conferência"}
FUSO = ZoneInfo("Europe/Lisbon")
# =====================================================================


def onze(liga_espn, evento_id, posicoes=None):
    """Onze oficial do jogo na ESPN: {id_equipa: {id_jogador: True (titular) / False (suplente)}}.
    Dicionário vazio se o onze ainda não foi divulgado (normalmente sai ~1 hora antes do jogo).
    Quem não está na lista (lesionado, suspenso, não convocado) não joga.
    posicoes: dicionário a preencher com a posição de cada titular neste onze ({id_jogador: "CF", "AM-L", ...})."""
    js = get_json(f"{ESPN.format(liga=liga_espn)}/summary?event={evento_id}") or {}
    out = {}
    for eq in js.get("rosters") or []:
        jogadores = {}
        for r in eq.get("roster") or []:
            at = r.get("athlete") or {}
            if at.get("id"):
                jogadores[str(at["id"])] = bool(r.get("starter"))
                if posicoes is not None and r.get("starter"):
                    posicoes[str(at["id"])] = (r.get("position") or {}).get("abbreviation", "")
        if jogadores:
            out[str((eq.get("team") or {}).get("id", ""))] = jogadores
    return out


def linhas_equipa(base, ordem, liga_espn, eq_id, eq_nome, lam_eq, lam_adv, xi):
    """Linhas do relatório para uma equipa. lam_eq/lam_adv podem ser None (jogo sem odds)."""
    out = []
    lista = quotas(plantel(liga_espn, eq_id))
    xi_eq = xi.get(str(eq_id))
    fora_onze = []
    if xi_eq:                                     # onze conhecido: só titulares (e avisa quem ficou de fora)
        for p in lista[:TOP_POR_EQUIPA]:
            if not xi_eq.get(p["id"]):
                fora_onze.append(f"{p['nome']} ({'no banco' if p['id'] in xi_eq else 'fora dos convocados'})")
        lista = [p for p in lista if xi_eq.get(p["id"])]
    if fora_onze:
        out.append(dict(base, ordem=ordem, equipa=eq_nome, lam_equipa=lam_eq, jogador="", quota=9.0,
                        fora_onze=fora_onze, onze="sim"))
    tem_odds = lam_eq is not None and lam_adv is not None
    for p in lista[:TOP_POR_EQUIPA]:
        out.append(dict(base, ordem=ordem, equipa=eq_nome, lam_equipa=lam_eq, jogador=p["nome"], quota=p["quota"],
                        golos_jogador=int(p["golos"]), golos_equipa=int(p["golos_equipa"]), lesao=p["lesao"],
                        p_marcar=1 - exp(-lam_eq * p["quota"]) if tem_odds else np.nan,
                        p_primeiro=prob_primeiro(lam_eq, lam_adv, p["quota"]) if tem_odds else np.nan,
                        onze="sim" if xi_eq else "não"))
    return out


# ------------------------- competições europeias -------------------------
def _decimal(americana):
    """Odd americana (-200, +450) -> decimal (1,50; 5,50)."""
    try:
        a = float(str(americana).replace("+", "").strip())
    except (TypeError, ValueError):
        return None
    if a > 0:
        return 1 + a / 100
    if a < 0:
        return 1 + 100 / abs(a)
    return None


def _odd_fecho(d):
    """Odd de fecho (ou de abertura) de um bloco da ESPN como {"open": {"odds": "-180"}, "close": {...}}."""
    if not isinstance(d, dict):
        return _decimal(d), None
    for chave in ("close", "current", "open"):
        x = d.get(chave)
        if isinstance(x, dict) and (x.get("odds") or x.get("american") or x.get("value")):
            linha = x.get("line")
            try:
                linha = float(str(linha).lstrip("ouOU+")) if linha not in (None, "") else None
            except ValueError:
                linha = None
            return _decimal(x.get("odds") or x.get("american") or x.get("value")), linha
    return _decimal(d.get("moneyLine") or d.get("odds")), None


_LAMS = np.arange(0.15, 4.501, 0.025)
_K = np.arange(12)


def _pmf():
    from math import factorial
    fact = np.array([factorial(int(k)) for k in _K], float)
    return np.exp(-_LAMS[:, None]) * _LAMS[:, None] ** _K / fact[None, :]


def lambdas_odds(odd_c, odd_e, odd_f, linha=None, odd_mais=None, odd_menos=None):
    """Golos esperados (casa, fora) que melhor reproduzem as odds 1X2 (e mais/menos golos, se houver)."""
    if not (odd_c and odd_e and odd_f):
        return None
    inv = np.array([1 / odd_c, 1 / odd_e, 1 / odd_f])
    pc, pe, pf = inv / inv.sum()
    P = _pmf()                                     # P[i, k] = prob. de k golos com o lambda i
    F = np.cumsum(P, axis=1)
    Fm1 = np.hstack([np.zeros((len(_LAMS), 1)), F[:, :-1]])          # P(golos <= k-1)
    p_casa = P @ Fm1.T                                                # [i, j]: casa com lambda i ganha
    p_fora = Fm1 @ P.T
    erro = (p_casa - pc) ** 2 + (p_fora - pf) ** 2
    if linha and odd_mais and odd_menos and float(linha) % 1 == 0.5:
        k = int(linha)                                                 # mais de k,5 golos
        q = np.array([1 / odd_mais, 1 / odd_menos]); p_mais = q[0] / q.sum()
        ate_k = sum(np.outer(P[:, x], F[:, k - x]) for x in range(k + 1))   # P(total <= k)
        erro = erro + ((1 - ate_k) - p_mais) ** 2
    i, j = np.unravel_index(np.argmin(erro), erro.shape)
    return float(_LAMS[i]), float(_LAMS[j])


_CACHE_LIGA = {}


def liga_nacional(comp, eq_id):
    """Código ESPN do campeonato nacional da equipa (ex.: 'por.1'), ou None."""
    if eq_id not in _CACHE_LIGA:
        js = get_json(f"{ESPN.format(liga=comp)}/teams/{eq_id}") or {}
        t = js.get("team") or {}
        _CACHE_LIGA[eq_id] = ((t.get("defaultLeague") or {}).get("slug") or t.get("leagueAbbrev") or None)
    return _CACHE_LIGA[eq_id]


def jogos_uefa(comp, hoje):
    """Jogos de hoje (hora de Lisboa) de uma competição europeia, com as odds da ESPN."""
    out, vistos = [], set()
    for dia in (hoje, hoje + pd.Timedelta(days=1)):
        js = get_json(f"{ESPN.format(liga=comp)}/scoreboard?dates={dia:%Y%m%d}") or {}
        for ev in js.get("events", []):
            try:
                quando = pd.Timestamp(ev["date"]).tz_convert(FUSO)
                if quando.date() != hoje.date() or ev["id"] in vistos:
                    continue
                vistos.add(ev["id"])
                c = ev["competitions"][0]
                eq = {x["homeAway"]: x["team"] for x in c["competitors"]}
                lam = None
                for o in c.get("odds") or []:
                    ml = o.get("moneyline") or {}
                    oc, _ = _odd_fecho(ml.get("home"))
                    of, _ = _odd_fecho(ml.get("away"))
                    oe, _ = _odd_fecho(ml.get("draw") or o.get("drawOdds"))
                    tot = o.get("total") or {}
                    om, linha = _odd_fecho(tot.get("over"))
                    on, _ = _odd_fecho(tot.get("under"))
                    linha = linha or o.get("overUnder")
                    lam = lambdas_odds(oc, oe, of, linha, om, on)
                    if lam:
                        break
                out.append({"id": str(ev["id"]), "hora": f"{quando:%H:%M}", "casa_id": str(eq["home"]["id"]),
                            "casa": eq["home"].get("displayName", ""), "fora_id": str(eq["away"]["id"]),
                            "fora": eq["away"].get("displayName", ""), "lam": lam})
            except (KeyError, IndexError, TypeError, ValueError):
                continue
    return out


def analisar_uefa(hoje):
    linhas, sem_odds = [], []
    for comp, nome in COMPETICOES_UEFA.items():
        for ev in jogos_uefa(comp, hoje):
            lam = ev["lam"]
            if lam is None:
                sem_odds.append(f"{ev['casa']} vs {ev['fora']}")
            xi = onze(comp, ev["id"])
            base = {"hora": ev["hora"], "nome_liga": nome, "casa": ev["casa"], "fora": ev["fora"], "evento": ev["id"]}
            for ordem, eq_id, eq_nome, le, la in ((0, ev["casa_id"], ev["casa"], lam and lam[0], lam and lam[1]),
                                                   (1, ev["fora_id"], ev["fora"], lam and lam[1], lam and lam[0])):
                liga = liga_nacional(comp, eq_id) or comp
                novas = linhas_equipa(base, ordem, liga, eq_id, eq_nome, le, la, xi)
                if not novas and liga != comp:     # sem dados no campeonato: usa os da própria competição
                    novas = linhas_equipa(base, ordem, comp, eq_id, eq_nome, le, la, xi)
                if not novas:                      # a equipa aparece na mesma, com aviso
                    novas = [dict(base, ordem=ordem, equipa=eq_nome, lam_equipa=le, jogador="", quota=0.0,
                                  fora_onze=None, onze="não")]
                linhas += novas
    return linhas, sem_odds


def analisar(hoje):
    fx = ler_csv(URL_FIXTURES)
    if fx is None:
        print("AVISO: não consegui descarregar o fixtures.csv (só competições europeias)")
        fx = pd.DataFrame(columns=["Div", "Date", "Time", "HomeTeam", "AwayTeam"])
    fx["Date"] = pd.to_datetime(fx["Date"], dayfirst=True, errors="coerce")
    fx = fx[fx.Div.isin(LIGAS) & (fx.Date == hoje)]
    linhas, sem_ligacao, sem_odds, eventos = [], [], [], {}
    for _, j in fx.iterrows():
        liga_espn, nome_liga = LIGAS[j.Div]
        if liga_espn not in eventos:          # a ESPN agrupa por dia nos EUA: junta o dia e o seguinte
            eventos[liga_espn] = jogos_espn(liga_espn, hoje) + jogos_espn(liga_espn, hoje + pd.Timedelta(days=1))
        ev = ligar(j.HomeTeam, j.AwayTeam, eventos[liga_espn])
        if ev is None:
            sem_ligacao.append(f"{j.HomeTeam} vs {j.AwayTeam}")
            continue
        lm = lambdas_mercado(j)
        if lm is None:
            sem_odds.append(f"{j.HomeTeam} vs {j.AwayTeam}")
            continue
        xi = onze(liga_espn, ev["id"])
        base = {"hora": str(j.get("Time", "")), "nome_liga": nome_liga, "casa": j.HomeTeam, "fora": j.AwayTeam,
                "evento": ev["id"]}
        linhas += linhas_equipa(base, 0, liga_espn, ev["casa_id"], j.HomeTeam, lm[0], lm[1], xi)
        linhas += linhas_equipa(base, 1, liga_espn, ev["fora_id"], j.AwayTeam, lm[1], lm[0], xi)
    try:                                           # as competições europeias nunca podem impedir o relatório
        mais, sem_odds_uefa = analisar_uefa(hoje)
        linhas += mais
        sem_odds += sem_odds_uefa
    except Exception as e:
        print(f"AVISO: competições europeias falharam ({type(e).__name__}: {e})")
    C = pd.DataFrame(linhas)
    if len(C):
        C = C.sort_values(["hora", "evento", "ordem", "quota"], ascending=[True, True, True, False])
    return C, sem_ligacao, sem_odds


def mensagem(C, hoje, sem_ligacao, sem_odds):
    t = [f"⚽ Marcadores de todos os jogos de hoje — {hoje:%d/%m/%Y}",
         f"Para cada equipa, os {TOP_POR_EQUIPA} jogadores de quem mais depende para marcar."]
    if not len(C):
        t.append("\nSem jogos (ou sem dados) para hoje.")
    grupos = C.groupby(["hora", "casa", "fora", "nome_liga"], sort=False) if len(C) else []
    for (hora, casa, fora, liga), g in grupos:
        t.append(f"\n{liga} — {hora}\n{casa} vs {fora}")
        for equipa, ge in g.groupby("equipa", sort=False):
            estado = "✅ onze oficial" if (ge.onze == "sim").any() else "⏳ onze ainda não divulgado"
            le = ge.lam_equipa.iloc[0]
            golos = f"golos esperados {num(le)}" if pd.notna(le) else "sem odds"
            t.append(f"{equipa} ({golos}) — {estado}:")
            for _, c in ge.iterrows():
                if not c.jogador:
                    if isinstance(c.fora_onze, list):   # jogadores de topo que não são titulares
                        t.append(f"   ❌ Não é titular: {', '.join(c.fora_onze)}")
                    else:
                        t.append("   (sem dados suficientes dos jogadores desta equipa)")
                    continue
                aviso = f" ⚠️ {c.lesao}" if c.lesao else ""
                probs = (f" | marcar no jogo {pct(c.p_marcar)} | 1.º golo do jogo {pct(c.p_primeiro)}"
                         if pd.notna(c.p_marcar) else "")
                t.append(f"   • {c.jogador} — {int(c.golos_jogador)} dos {int(c.golos_equipa)} golos | quando a equipa marca, "
                         f"é ele em {c.quota:.0%}{probs}{aviso}")
    if sem_ligacao:
        t.append(f"\nℹ️ Jogos sem correspondência na ESPN: {', '.join(sem_ligacao[:8])}")
    if sem_odds:
        t.append(f"ℹ️ Jogos sem odds: {', '.join(sem_odds[:8])}")
    t.append("\n'Marcar no jogo' assume que joga o jogo todo. Com ⏳, o onze ainda não saiu (lesões e castigos "
             "podem não estar refletidos): volta a correr cerca de 1 hora antes do jogo.")
    return "\n".join(t)


def enviar_email(assunto, texto):
    remetente = os.environ.get("EMAIL_REMETENTE", "").strip()
    password = os.environ.get("EMAIL_PASSWORD", "").replace(" ", "").strip()
    destino = [d.strip() for d in os.environ.get("EMAIL_DESTINO", remetente).split(",") if d.strip()]
    if not remetente or not password or not destino:
        raise SystemExit("ERRO: faltam os segredos EMAIL_REMETENTE, EMAIL_PASSWORD e/ou EMAIL_DESTINO no GitHub")
    msg = EmailMessage()
    msg["Subject"], msg["From"], msg["To"] = assunto, remetente, ", ".join(destino)
    msg.set_content(texto)
    with smtplib.SMTP_SSL(SMTP_SERVIDOR, SMTP_PORTA, timeout=60) as s:
        s.login(remetente, password)
        s.send_message(msg)
    print(f"Email enviado para {', '.join(destino)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-envio", action="store_true", help="só mostra no ecrã")
    ap.add_argument("--sem-telegram", action="store_true", help=argparse.SUPPRESS)   # nome antigo de --sem-envio
    ap.add_argument("--telegram", action="store_true", help="envia para o Telegram em vez do email")
    args = ap.parse_args()
    hoje = pd.Timestamp(datetime.now(timezone.utc).date())
    C, sem_ligacao, sem_odds = analisar(hoje)
    texto = mensagem(C, hoje, sem_ligacao, sem_odds)
    print(texto)
    if args.sem_envio or args.sem_telegram:
        return
    if args.telegram:
        enviar_telegram(texto)
    else:
        n_jogos = C.evento.nunique() if len(C) else 0
        enviar_email(f"⚽ Marcadores de hoje — {hoje:%d/%m/%Y} ({n_jogos} jogos)", texto)


if __name__ == "__main__":
    main()

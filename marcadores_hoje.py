#!/usr/bin/env python3
"""
Marcadores de TODOS os jogos de hoje: para cada equipa, os 2 jogadores de quem ela mais depende para marcar.

Usa os mesmos dados e cálculos do marcador.py (golos esperados das odds do fixtures.csv do football-data.co.uk e
golos/remates à baliza dos jogadores na ESPN), mas mostra todos os jogos de hoje, sem critérios, e não mexe no
registo da estratégia (registo_marcador.csv).

Para cada jogador:
  - quando a equipa marca, é ele em X% dos golos  (quota do jogador nos golos da equipa)
  - marcar no jogo: probabilidade de marcar pelo menos 1 golo (assume que é titular e joga o jogo todo)
  - 1.º golo do jogo: probabilidade de marcar o primeiro golo do jogo

Uso:
  python marcadores_hoje.py                 # envia para o Telegram
  python marcadores_hoje.py --sem-telegram  # só mostra no ecrã
"""
import argparse
from datetime import datetime, timezone
from math import exp

import pandas as pd

from alertas_futebol import URL_FIXTURES, enviar_telegram, lambdas_mercado, ler_csv
from marcador import LIGAS_MARCADOR, jogos_espn, ligar, num, pct, plantel, prob_primeiro, quotas

# ============================ CONFIGURAÇÃO ============================
LIGAS = dict(LIGAS_MARCADOR, **{       # as 7 ligas do marcador.py + estas
    "T1": ("tur.1", "Süper Lig"), "D2": ("ger.2", "2. Bundesliga"), "B1": ("bel.1", "Liga Belga"),
    "SC0": ("sco.1", "Scottish Premiership"), "G1": ("gre.1", "Super League Grécia"),
})
TOP_POR_EQUIPA = 2                     # jogadores mostrados por equipa
# =====================================================================


def analisar(hoje):
    fx = ler_csv(URL_FIXTURES)
    if fx is None:
        raise SystemExit("ERRO: não consegui descarregar o fixtures.csv")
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
        for ordem, eq_id, eq_nome, lam_eq, lam_adv in ((0, ev["casa_id"], j.HomeTeam, lm[0], lm[1]),
                                                        (1, ev["fora_id"], j.AwayTeam, lm[1], lm[0])):
            for p in quotas(plantel(liga_espn, eq_id))[:TOP_POR_EQUIPA]:
                linhas.append({"hora": str(j.get("Time", "")), "nome_liga": nome_liga, "casa": j.HomeTeam,
                               "fora": j.AwayTeam, "evento": ev["id"], "ordem": ordem, "equipa": eq_nome,
                               "lam_equipa": lam_eq, "jogador": p["nome"], "quota": p["quota"],
                               "golos_jogador": int(p["golos"]), "golos_equipa": int(p["golos_equipa"]),
                               "lesao": p["lesao"], "p_marcar": 1 - exp(-lam_eq * p["quota"]),
                               "p_primeiro": prob_primeiro(lam_eq, lam_adv, p["quota"])})
    C = pd.DataFrame(linhas)
    if len(C):
        C = C.sort_values(["hora", "evento", "ordem", "quota"], ascending=[True, True, True, False])
    return C, sem_ligacao, sem_odds


def mensagem(C, hoje, sem_ligacao, sem_odds):
    t = [f"⚽ Marcadores de todos os jogos de hoje — {hoje:%d/%m/%Y}",
         f"Para cada equipa, os {TOP_POR_EQUIPA} jogadores de quem mais depende para marcar."]
    if not len(C):
        t.append("\nSem jogos (ou sem dados) para hoje.")
    for (hora, casa, fora, liga), g in C.groupby(["hora", "casa", "fora", "nome_liga"], sort=False):
        t.append(f"\n{liga} — {hora}\n{casa} vs {fora}")
        for equipa, ge in g.groupby("equipa", sort=False):
            t.append(f"{equipa} (golos esperados {num(ge.lam_equipa.iloc[0])}):")
            for _, c in ge.iterrows():
                aviso = f" ⚠️ {c.lesao}" if c.lesao else ""
                t.append(f"   • {c.jogador} — {c.golos_jogador} dos {c.golos_equipa} golos | quando a equipa marca, "
                         f"é ele em {c.quota:.0%} | marcar no jogo {pct(c.p_marcar)} | "
                         f"1.º golo do jogo {pct(c.p_primeiro)}{aviso}")
    if sem_ligacao:
        t.append(f"\nℹ️ Jogos sem correspondência na ESPN: {', '.join(sem_ligacao[:8])}")
    if sem_odds:
        t.append(f"ℹ️ Jogos sem odds no fixtures.csv: {', '.join(sem_odds[:8])}")
    t.append("\n'Marcar no jogo' assume que é titular e joga o jogo todo: confirma o onze oficial.")
    return "\n".join(t)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sem-telegram", action="store_true")
    args = ap.parse_args()
    hoje = pd.Timestamp(datetime.now(timezone.utc).date())
    C, sem_ligacao, sem_odds = analisar(hoje)
    texto = mensagem(C, hoje, sem_ligacao, sem_odds)
    print(texto)
    if not args.sem_telegram:
        enviar_telegram(texto)


if __name__ == "__main__":
    main()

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
# =====================================================================


def onze(liga_espn, evento_id):
    """Onze oficial do jogo na ESPN: {id_equipa: {id_jogador: True (titular) / False (suplente)}}.
    Dicionário vazio se o onze ainda não foi divulgado (normalmente sai ~1 hora antes do jogo).
    Quem não está na lista (lesionado, suspenso, não convocado) não joga."""
    js = get_json(f"{ESPN.format(liga=liga_espn)}/summary?event={evento_id}") or {}
    out = {}
    for eq in js.get("rosters") or []:
        jogadores = {}
        for r in eq.get("roster") or []:
            at = r.get("athlete") or {}
            if at.get("id"):
                jogadores[str(at["id"])] = bool(r.get("starter"))
        if jogadores:
            out[str((eq.get("team") or {}).get("id", ""))] = jogadores
    return out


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
        xi = onze(liga_espn, ev["id"])
        for ordem, eq_id, eq_nome, lam_eq, lam_adv in ((0, ev["casa_id"], j.HomeTeam, lm[0], lm[1]),
                                                        (1, ev["fora_id"], j.AwayTeam, lm[1], lm[0])):
            lista = quotas(plantel(liga_espn, eq_id))
            xi_eq = xi.get(str(eq_id))
            fora_onze = []
            if xi_eq:                             # onze conhecido: só titulares (e avisa quem ficou de fora)
                for p in lista[:TOP_POR_EQUIPA]:
                    if not xi_eq.get(p["id"]):
                        fora_onze.append(f"{p['nome']} ({'no banco' if p['id'] in xi_eq else 'fora dos convocados'})")
                lista = [p for p in lista if xi_eq.get(p["id"])]
            if fora_onze:
                linhas.append({"hora": str(j.get("Time", "")), "nome_liga": nome_liga, "casa": j.HomeTeam,
                               "fora": j.AwayTeam, "evento": ev["id"], "ordem": ordem, "equipa": eq_nome,
                               "lam_equipa": lam_eq, "jogador": "", "quota": 9.0, "fora_onze": fora_onze,
                               "onze": "sim"})
            for p in lista[:TOP_POR_EQUIPA]:
                linhas.append({"hora": str(j.get("Time", "")), "nome_liga": nome_liga, "casa": j.HomeTeam,
                               "fora": j.AwayTeam, "evento": ev["id"], "ordem": ordem, "equipa": eq_nome,
                               "lam_equipa": lam_eq, "jogador": p["nome"], "quota": p["quota"],
                               "golos_jogador": int(p["golos"]), "golos_equipa": int(p["golos_equipa"]),
                               "lesao": p["lesao"], "p_marcar": 1 - exp(-lam_eq * p["quota"]),
                               "p_primeiro": prob_primeiro(lam_eq, lam_adv, p["quota"]),
                               "onze": "sim" if xi_eq else "não"})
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
            t.append(f"{equipa} (golos esperados {num(ge.lam_equipa.iloc[0])}) — {estado}:")
            for _, c in ge.iterrows():
                if not c.jogador:                # jogadores de topo que não são titulares
                    t.append(f"   ❌ Não é titular: {', '.join(c.fora_onze)}")
                    continue
                aviso = f" ⚠️ {c.lesao}" if c.lesao else ""
                t.append(f"   • {c.jogador} — {int(c.golos_jogador)} dos {int(c.golos_equipa)} golos | quando a equipa marca, "
                         f"é ele em {c.quota:.0%} | marcar no jogo {pct(c.p_marcar)} | "
                         f"1.º golo do jogo {pct(c.p_primeiro)}{aviso}")
    if sem_ligacao:
        t.append(f"\nℹ️ Jogos sem correspondência na ESPN: {', '.join(sem_ligacao[:8])}")
    if sem_odds:
        t.append(f"ℹ️ Jogos sem odds no fixtures.csv: {', '.join(sem_odds[:8])}")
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

#!/usr/bin/env python3
"""Jogos que a folha escolhia num dia (BTTS >= 65% e 2GV >= 13%), prontos para o separador "jogos folha" do Google Sheets.

Uso:  python jogos_folha.py AAAA-MM-DD      (lê historico_jogos.csv; escreve uma lista JSON de linhas)
Colunas: Data, Liga, Casa, Fora, BTTS, 2GV, Resultado, Golos totais, 2GV ocorreu, Também pelas odds (S/N).
"""
import json
import sys

import pandas as pd

from analise_semanal import LIGAS_COMPARACAO, LIM_FILTRO, _num, ler_historico, p_eventos, passa_folha

NOMES = {"E0": "Premier League Inglaterra", "SP1": "La Liga Espanha", "D1": "Bundesliga 1 Alemanha", "D2": "2. Bundesliga",
         "I1": "Serie A Italia", "F1": "Ligue 1 França", "P1": "Primeira Liga Portugal", "T1": "Super Lig Turquia",
         "N1": "Eredivisie Paises Baixos"}      # como no separador "resultados"


def linhas(dia):
    h = ler_historico()
    out = []
    for r in h[(h.data_jogo == dia) & h.liga.isin(LIGAS_COMPARACAO)].sort_values("hora").itertuples():
        if pd.isna(_num(r.btts)) or not passa_folha(r):      # sem números da folha não conta
            continue
        tem_odds = pd.notna(r.lc) and pd.notna(r.lf)
        odds = "" if not tem_odds else "S" if p_eventos(r.lc, r.lf)[1] >= LIM_FILTRO else "N"
        out.append([dia, NOMES[r.liga], r.casa, r.fora, round(_num(r.btts), 4), round(_num(r.raros9), 4), "", "", "", odds])
    return out


if __name__ == "__main__":
    print(json.dumps(linhas(sys.argv[1]), ensure_ascii=False))

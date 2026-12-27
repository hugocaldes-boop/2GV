#!/usr/bin/env python3
"""Marcadores 1GV de um dia, prontos para o separador "1gv" do Google Sheets.

Uso:  python linhas_1gv.py AAAA-MM-DD LINHA      (LINHA = número da primeira linha livre)
Escreve os pedidos (JSON) para o update_spreadsheet: copiam o formato da linha de cima e preenchem as linhas novas.
Colunas: Hora, Jogo, Jogador, Prob. marcar, Odd justa, Odd pré-jogo, empate, Odd live, Marcou?, Equipa, Data, Notas.
As odds são as do jogo (jogos_1gv.csv); "Odd live" e "Marcou?" ficam para preencher à mão.
"""
import json
import sys
from datetime import date
from math import exp

import pandas as pd


def _pc(x):
    return f"{100 * x:.1f}%".replace(".", ",")


def linhas(dia, primeira):
    R = pd.read_csv("registo_marcador.csv", dtype=str, encoding="utf-8").fillna("")
    J = pd.read_csv("jogos_1gv.csv", dtype=str, encoding="utf-8").fillna("")
    out = []
    for j in J[J.data_jogo == dia].sort_values("hora", kind="stable").itertuples():
        for equipa, odd in ((j.casa, j.odd_1), (j.fora, j.odd_2)):
            for r in R[(R.data_jogo == dia) & (R.casa == j.casa) & (R.fora == j.fora) & (R.equipa == equipa)].itertuples():
                quota = float(r.quota)
                marcar = 1 - exp(-float(r.lam_equipa) * quota)      # marcar em qualquer altura do jogo
                n = primeira + len(out)
                nota = f"Modelo: {r.golos_jogador} golos, quota {100 * quota:.0f}%, 1.º golo {_pc(float(r.p_primeiro))}."
                out.append([j.hora, f"{j.casa} vs {j.fora}", r.jogador, round(marcar, 3), f"=1/D{n}",
                            float(odd), float(j.odd_x), "", False, equipa, dia, nota])
    return out


SEPARADOR = 889267222      # sheetId do separador "1gv"


def _valor(v, col):
    if v == "":
        return {}
    if col == 0:                                   # hora -> fração do dia
        h, m = v.split(":")
        x = {"numberValue": round((int(h) * 60 + int(m)) / 1440, 10)}
    elif col == 10:                                # data -> número de série do Sheets
        x = {"numberValue": (date.fromisoformat(v) - date(1899, 12, 30)).days}
    elif isinstance(v, bool):
        x = {"boolValue": v}
    elif isinstance(v, str):
        x = {"formulaValue": v} if v.startswith("=") else {"stringValue": v}
    else:
        x = {"numberValue": v}
    return {"userEnteredValue": x}


def pedidos(L, primeira):
    if not L:
        return []
    def zona(l0, l1, c0, c1):
        return {"sheetId": SEPARADOR, "startRowIndex": l0, "endRowIndex": l1, "startColumnIndex": c0, "endColumnIndex": c1}
    i, n = primeira - 1, len(L)
    return [{"copyPaste": {"source": zona(i - 1, i, 0, 12), "destination": zona(i, i + n, 0, 12), "pasteType": "PASTE_FORMAT"}},
            {"copyPaste": {"source": zona(i - 1, i, 8, 9), "destination": zona(i, i + n, 8, 9), "pasteType": "PASTE_NORMAL"}},
            {"updateCells": {"start": {"sheetId": SEPARADOR, "rowIndex": i, "columnIndex": 0}, "fields": "userEnteredValue",
                             "rows": [{"values": [_valor(v, c) for c, v in enumerate(l)]} for l in L]}}]


if __name__ == "__main__":
    n = int(sys.argv[2])
    print(json.dumps(pedidos(linhas(sys.argv[1], n), n), ensure_ascii=False))

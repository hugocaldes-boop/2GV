#!/usr/bin/env python3
"""
Previsão de 1GV às 08:00 (hora de Lisboa) do dia dos jogos: uma imagem com todos os jogos desse dia em jogos_1gv.csv, os
marcadores previstos (ainda sem os onzes) e a perda inicial abaixo da qual vale a pena apostar. Os alertas com o onze oficial são do onzes_1gv.py.

O GitHub atrasa as tarefas agendadas, por isso a execução pode começar de madrugada e espera pelas 08:00. Se só arrancar
depois, envia logo, apenas com os jogos que ainda não começaram. previsao_enviada.csv garante um só envio por dia.

Uso:
  python previsao_1gv.py --git                              # modo agendado
  python previsao_1gv.py --sem-telegram --data 2026-12-26   # guarda previsao_1.png, sem enviar nem registar
"""
import argparse
import os
import time
from datetime import datetime, timedelta

import pandas as pd

import ausencias
import marcador as mk
import onzes_1gv as oz
from alertas_futebol import enviar_foto, enviar_telegram

HORA_ENVIO = 8
FICHEIRO = os.path.join(mk.PASTA, "previsao_enviada.csv")


def ja_enviada(dia):
    return os.path.exists(FICHEIRO) and dia in set(pd.read_csv(FICHEIRO, dtype=str).data_jogo)


def prever(r, reg):
    """Os dados do cartão com o jogador de maior quota de cada equipa e a alternativa (o segundo); sem contar com quem não deve jogar
    (ausencias.py); sem ESPN, os marcadores do registo."""
    comp = oz.competicao(r.liga)
    try:
        ev = comp and mk.ligar(r.casa, r.fora, mk.jogos_espn(comp[0], pd.Timestamp(r.data_jogo)))
        lam = oz.golos_esperados(r, reg)
        if ev and lam:
            equipas = []
            for i, nome, le, la in ((ev["casa_id"], r.casa, *lam), (ev["fora_id"], r.fora, *lam[::-1])):
                todos = mk.quotas(mk.plantel(comp[1], i))
                aus = ausencias.ausentes(comp[1], i, ev["casa"] if i == ev["casa_id"] else ev["fora"], todos, pd.Timestamp(ev["data"]))
                podem = [p for p in todos if aus.get(p["id"], ("",))[0] != "fora"]
                q = ausencias.com_regressos(comp[1], i, podem, pd.Timestamp(ev["data"]))[:2]      # o marcador e a alternativa
                antes = [p for p in todos if p not in podem and (not q or p["quota"] > q[0]["quota"])]      # seriam escolhidos antes deste
                retirados = [f"{p['nome']} ({aus[p['id']][1]})" for p in antes]
                duvida = ", ".join(x for x in ((aus[q[0]["id"]][1] if q[0]["id"] in aus else ""), q[0].get("regresso", "")) if x) if q else ""
                equipas.append({"nome": nome, "le": le, "la": la, "nao_titular": [], "retirados": retirados, "duvida": duvida,
                                "titulares": [dict(p, prob=mk.prob_primeiro(le, la, p["quota"]), em_duvida=p["id"] in aus) for p in q]})
            return {"lam": lam, "equipas": equipas, "evento": ev["id"], "comp": comp[0], "ids": (ev["casa_id"], ev["fora_id"])}
    except Exception as ex:
        print(f"AVISO: {r.casa}–{r.fora} sem dados da ESPN ({type(ex).__name__}: {ex}); uso o registo.")
    return oz.previsto(r, reg, "")


def preparar(jogos):
    """[(r, dados, cartão)] do maior limite de perda para o menor; os que não têm contas ficam no fim."""
    R, out = mk.ler_registo(), []
    for r, _ in jogos:
        a = prever(r, R[(R.data_jogo == r.data_jogo) & (R.casa == r.casa) & (R.fora == r.fora)])
        out.append((r, a, oz.dados_cartao(r, a)))
    return sorted(out, key=lambda x: (x[2]["limite"] is None, -(x[2]["limite"] or 0)))


def imagens(L):
    try:
        import cartao_previsao
        return cartao_previsao.gerar_paginas([j for _, _, j in L])
    except Exception as ex:
        print(f"AVISO: não consegui gerar a imagem ({type(ex).__name__}: {ex}); envio em texto.")
        return []


def enviar(L, dia):
    texto = "\n".join([f"🔮 Previsão 1GV · {dia:%d/%m} · PROVISÓRIA"] + [f"{r.hora} {oz.legenda_curta(r, a)}" for r, a, _ in L]
                      + ["👉 Aposta só se a perda inicial for inferior ao valor de cada jogo.", "⚠️ Marcadores provisórios, ainda sem os onzes. Quando saírem os 11 iniciais, envio os marcadores definitivos."])
    fora = [f"🚑 {e['nome']}: sem {', '.join(e['retirados'])}" for _, a, _ in L for e in a["equipas"] if e.get("retirados")]
    texto += "\n" + "\n".join(fora) if fora else ""
    pngs = imagens(L)
    try:
        if len(pngs) == 1:
            enviar_foto(pngs[0], f"🔮 Previsão 1GV · {dia:%d/%m} · PROVISÓRIA\n⚠️ Marcadores provisórios, ainda sem os onzes. Quando saírem os 11 iniciais, envio os marcadores definitivos.")
            return
        if pngs:
            oz.enviar_album(pngs, f"🔮 Previsão 1GV · {dia:%d/%m} · PROVISÓRIA\n⚠️ Marcadores provisórios, ainda sem os onzes. Quando saírem os 11 iniciais, envio os marcadores definitivos.")
            return
    except Exception as ex:
        print(f"AVISO: o Telegram não aceitou a imagem ({type(ex).__name__}); envio em texto.")
    enviar_telegram(texto)


def registar(dia, agora, com_git):
    d = pd.read_csv(FICHEIRO, dtype=str) if os.path.exists(FICHEIRO) else pd.DataFrame(columns=["data_jogo", "enviado_em"])
    d.loc[len(d)] = [dia, f"{agora:%Y-%m-%d %H:%M}"]
    d.to_csv(FICHEIRO, index=False, encoding="utf-8")
    if not com_git:
        return
    oz.git("add", FICHEIRO)
    oz.git("commit", "-m", "1GV: previsão enviada")
    for _ in range(3):
        if oz.git("pull", "--rebase").returncode:
            oz.git("rebase", "--abort")
        if oz.git("push").returncode == 0:
            return
        time.sleep(5)
    print("AVISO: não consegui guardar no repositório que a previsão foi enviada.")


def registar_marcadores(L, com_git):
    """O registo_marcador.csv fica com os marcadores desta previsão. Commit à parte do anterior: se falhar, a previsão não volta a ser enviada."""
    for _ in range(3):
        if com_git:
            oz.git("pull", "--rebase")
        for r, a, _ in L:
            oz.atualizar_registo(r, a)
        if not com_git:
            return
        oz.git("add", mk.FICHEIRO_REGISTO)
        if oz.git("diff", "--cached", "--quiet").returncode == 0:
            return
        oz.git("commit", "-m", "1GV: marcadores da previsão no registo")
        if oz.git("push").returncode == 0:
            return
        oz.git("reset", "--hard", "HEAD~1")          # alguém gravou entretanto: tira só este commit e recomeça
        time.sleep(5)
    print("AVISO: não consegui guardar os marcadores da previsão no registo.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--git", action="store_true")
    ap.add_argument("--sem-telegram", action="store_true")
    ap.add_argument("--data", help="AAAA-MM-DD, só com --sem-telegram")
    a = ap.parse_args()
    if a.sem_telegram:
        L = preparar(oz.jogos_de_hoje(datetime.strptime(a.data, "%Y-%m-%d") if a.data else datetime.now(oz.FUSO)))
        for n, png in enumerate(imagens(L) if L else [], 1):
            open(f"previsao_{n}.png", "wb").write(png)
        print("\n".join(f"{r.hora} {oz.legenda_curta(r, d)}" for r, d, _ in L) or "Sem jogos.")
        return
    agora = datetime.now(oz.FUSO)
    alvo = agora.replace(hour=HORA_ENVIO, minute=0, second=0, microsecond=0)
    if agora < alvo:
        if alvo - agora > timedelta(hours=5):
            print("Ainda falta muito para as 08:00.")
            return
        print(f"À espera das 08:00 ({(alvo - agora).seconds // 60} min)", flush=True)
        time.sleep((alvo - agora).total_seconds())
        if a.git:
            oz.git("pull", "--ff-only")          # apanha jogos acrescentados entretanto à lista
        agora = datetime.now(oz.FUSO)
    dia = f"{agora:%Y-%m-%d}"
    jogos = [x for x in oz.jogos_de_hoje(agora) if x[1] > agora]
    if ja_enviada(dia) or not jogos:
        print("Previsão já enviada." if ja_enviada(dia) else "Sem jogos de 1GV por começar hoje.")
        return
    L = preparar(jogos)
    enviar(L, agora)
    registar(dia, agora, a.git)
    registar_marcadores(L, a.git)


if __name__ == "__main__":
    main()

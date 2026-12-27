#!/usr/bin/env python3
"""
Alerta de 1GV com os onzes oficiais: quando sai o onze de um jogo de jogos_1gv.csv, envia para o Telegram uma imagem
(cartao_1gv.py; se falhar, texto) com o marcador a escolher em cada equipa (só titulares), a probabilidade de pagar a dobrar e se a perda inicial compensa.

O GitHub atrasa as tarefas agendadas (costumam correr de hora a hora, mas chegam a falhar várias horas). Por isso, cada execução que encontre
um jogo a começar nos próximos JANELA_MIN minutos fica à espera e vê de INTERVALO_S em INTERVALO_S segundos se o onze já saiu.

Se o marcador registado de manhã não for titular, é trocado no registo_marcador.csv pelo melhor titular (sempre antes do jogo).
Os jogos já avisados ficam em onzes_enviados.csv.

Os jogos que começam à mesma hora vão num só alerta (uma imagem com todos; com mais de 3 jogos, várias imagens na mesma mensagem).
Espera que saiam os onzes de todos; se faltar algum a ESPERA_GRUPO_MIN minutos do início, envia já os prontos e o resto depois.

Uso:
  python onzes_1gv.py --git            # modo agendado: espera, envia e guarda no repositório
  python onzes_1gv.py --sem-telegram   # uma passagem, só no ecrã, sem guardar nada
  python onzes_1gv.py --sem-telegram --todos   # idem, para todos os jogos de hoje, mesmo já começados ou avisados
"""
import argparse
import os
import subprocess
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd
import requests

import ausencias
import marcador as mk
from alertas_futebol import enviar_foto, enviar_telegram
from analise_semanal import ev_jogo, ler_jogos_1gv, p_nao_ganha_se_abrir, pc
from marcadores_hoje import LIGAS, lambdas_odds, onze

FUSO = ZoneInfo("Europe/Lisbon")
JANELA_MIN = 300          # a esta distância do início, a execução já fica à espera do jogo
VIGIAR_MIN = 150          # e a partir daqui procura o onze na ESPN (sai ~60-75 min antes)
INTERVALO_S = 90
AVISO_SEM_ONZE_MIN = 15   # sem onze a esta distância do início, avisa que tens de confirmar à mão
AVISO_NAO_SEGUIDO_MIN = 60    # jogos de competições que a ESPN não tem: lembra os marcadores registados
ESPERA_GRUPO_MIN = 40     # jogos à mesma hora vão num só alerta; a esta distância do início, envia os prontos sem esperar pelos outros
FICHEIRO_ENVIADOS = os.path.join(mk.PASTA, "onzes_enviados.csv")
NOMES_EXTRA = {"SASC": "Supertaça da Arábia Saudita"}      # competições da lista que a ESPN não tem
CHAVE = ["data_jogo", "casa", "fora"]


def competicao(cod):
    """(competição na ESPN, campeonato dos números dos jogadores, nome) ou None se o robô não a segue."""
    if cod in mk.TACAS:
        return mk.TACAS[cod]
    if cod in LIGAS:
        return LIGAS[cod][0], LIGAS[cod][0], LIGAS[cod][1]
    return None


def ler_enviados():
    if os.path.exists(FICHEIRO_ENVIADOS):
        return pd.read_csv(FICHEIRO_ENVIADOS, dtype=str).fillna("")
    return pd.DataFrame(columns=CHAVE + ["enviado_em", "tipo"])


def jogos_de_hoje(agora):
    """Jogos de hoje em jogos_1gv.csv, com a hora de início (hora de Lisboa)."""
    bruto = pd.read_csv(mk.FICHEIRO_1GV, dtype=str).fillna("").drop_duplicates(CHAVE, keep="last")
    d = bruto.merge(ler_jogos_1gv()[CHAVE + ["perda"]], on=CHAVE)
    out = []
    for r in d[d.data_jogo == f"{agora:%Y-%m-%d}"].itertuples():
        try:
            inicio = datetime.strptime(f"{r.data_jogo} {r.hora}", "%Y-%m-%d %H:%M").replace(tzinfo=FUSO)
        except ValueError:
            print(f"AVISO: {r.casa}–{r.fora} sem hora válida em jogos_1gv.csv")
            continue
        out.append((r, inicio))
    return out


def golos_esperados(r, reg):
    """(lam_casa, lam_fora): os do registo da manhã (têm as odds de golos) ou, sem eles, os das odds 1X2 da lista."""
    for eq, inverte in ((r.casa, False), (r.fora, True)):
        x = reg[reg.equipa == eq]
        if len(x):
            a, b = float(x.lam_equipa.iloc[0]), float(x.lam_adversario.iloc[0])
            return (b, a) if inverte else (a, b)
    odds = [pd.to_numeric(o.replace(",", "."), errors="coerce") for o in (r.odd_1, r.odd_x, r.odd_2)]
    return lambdas_odds(*odds) if all(o > 1 for o in odds) else None


def analisar(r, reg):
    """None se o onze ainda não saiu; senão {"evento", "equipas": [...], "lam"}."""
    comp, liga, _ = competicao(r.liga)
    dia = pd.Timestamp(r.data_jogo)
    ev = mk.ligar(r.casa, r.fora, mk.jogos_espn(comp, dia))
    if ev is None:
        return None
    xi = onze(comp, ev["id"])
    ids = (ev["casa_id"], ev["fora_id"])
    if any(sum(xi.get(i, {}).values()) < 11 for i in ids):      # só com os 11 titulares das duas equipas
        return None
    lam = golos_esperados(r, reg)
    equipas = []
    for eq_id, nome, le, la in ((ids[0], r.casa, *(lam or (None, None))), (ids[1], r.fora, *((lam or (None, None))[::-1]))):
        lista = mk.quotas(mk.plantel(liga, eq_id))
        lista = ausencias.com_regressos(liga, eq_id, [p for p in lista if xi[eq_id].get(p["id"])], pd.Timestamp(ev["data"]))
        titulares = [dict(p, prob=mk.prob_primeiro(le, la, p["quota"]) if lam else None) for p in lista]
        antes = reg[reg.equipa == nome]
        fora = [x for x in antes.itertuples() if not xi[eq_id].get(str(x.id_jogador))]
        equipas.append({"nome": nome, "le": le, "la": la, "titulares": titulares[:2], "regressos": any(p.get("regresso") for p in titulares),
                        "nao_titular": [f"{x.jogador} ({'no banco' if str(x.id_jogador) in xi[eq_id] else 'fora da convocatória'})"
                                        for x in fora]})
    return {"evento": ev["id"], "comp": comp, "ids": ids, "equipas": equipas, "lam": lam}


def contas(r, a):
    """P(pagar a dobrar), perda, perda máxima, lucro esperado por 100 € e veredito ("sim", "quase", "nao" ou "" se faltar algo)."""
    L = None if pd.isna(r.perda) else float(r.perda)
    c = {"p": None, "perda": L, "maximo": None, "ev": None, "veredito": ""}
    if a["lam"] is None or not all(e["titulares"] for e in a["equipas"]):
        return c
    p = sum(e["titulares"][0]["prob"] * p_nao_ganha_se_abrir(e["le"], e["la"]) for e in a["equipas"])
    c.update(p=p, maximo=p / (1 + p))
    if L is not None:
        ev = 100 * ev_jogo(p, L)
        c.update(ev=ev, veredito="sim" if ev >= 1 else "quase" if ev > 0 else "nao")
    return c


def veredito(c):
    if c["p"] is None:
        return "Não consigo calcular se compensa."
    if c["ev"] is None:
        return "Sem odds na lista: não consigo calcular a perda."
    p, L, maximo, ev = c["p"], c["perda"], c["maximo"], c["ev"]
    sinal = {"sim": "✅ Compensa", "quase": "🟡 Margem quase nula", "nao": "❌ Não compensa"}[c["veredito"]]
    return (f"Paga a dobrar: {pc(p)} · perda {pc(L)} (máximo {pc(maximo)})\n{sinal}: {ev:+.2f} € por 100 €").replace(".", ",")


def mensagem(r, a):
    t = [f"📋 1GV · onze oficial — {competicao(r.liga)[2]}", f"{r.casa} vs {r.fora} · {r.hora}"]
    for e in a["equipas"]:
        t.append(f"\n{e['nome']}")
        if e["nao_titular"]:
            t.append(f"❌ Não é titular: {', '.join(e['nao_titular'])}")
        if not e["titulares"]:
            t.append("Sem dados suficientes dos titulares.")
            continue
        for i, p in enumerate(e["titulares"]):
            t.append(f"{'⚽' if i == 0 else '   alternativa:'} {p['nome']}" + (f" — 1.º golo {pc(p['prob'])}" if p["prob"] else "") + (f" · ⚠️ {p['regresso']}" if p.get("regresso") else ""))
    t.append("\n" + veredito(contas(r, a)))
    t.append("Confirma as odds e quem marca os penáltis antes de apostar.")
    return "\n".join(t)


def previsto(r, reg, motivo):
    """Os mesmos dados que analisar(), mas com os marcadores registados, para quando não há onze oficial."""
    lam = golos_esperados(r, reg)
    le, lf = lam or (None, None)
    equipas = []
    for nome, x, y in ((r.casa, le, lf), (r.fora, lf, le)):
        m = [{"nome": z.jogador, "prob": float(z.p_primeiro)} for z in reg[reg.equipa == nome].itertuples()]
        equipas.append({"nome": nome, "le": x, "la": y, "titulares": m[:1], "nao_titular": []})
    comp = competicao(r.liga)
    return {"lam": lam, "equipas": equipas, "comp": comp and comp[0], "ids": None, "aviso": f"{motivo} Confirma o onze à mão antes de apostar."}


def dados_cartao(r, a):
    j = {"dia": datetime.strptime(r.data_jogo, "%Y-%m-%d"), "hora": r.hora, "liga": (competicao(r.liga) or ("", "", NOMES_EXTRA.get(r.liga, r.liga)))[2],
         "equipas": a["equipas"], "aviso": a.get("aviso"), **contas(r, a)}
    if a["ids"]:
        import cartao_1gv
        cartao_1gv.juntar_emblemas(j, a["comp"], a["ids"])
    return j


def imagem(r, a):
    """PNG do cartão, ou None se não der para o gerar (nesse caso envia-se o texto)."""
    try:
        import cartao_1gv
        return cartao_1gv.gerar(dados_cartao(r, a))
    except Exception as ex:
        print(f"AVISO: não consegui gerar a imagem ({type(ex).__name__}: {ex}); envio em texto.")
        return None


def imagens_grupo(lote):
    """PNGs com os jogos do lote que têm dados (vários por imagem), ou None se não der."""
    try:
        import cartao_1gv
        js = [dados_cartao(r, a) for r, _, _, a, _, _ in lote if a]
        return cartao_1gv.gerar_varios(js) if js else None
    except Exception as ex:
        print(f"AVISO: não consegui gerar as imagens ({type(ex).__name__}: {ex}); envio em texto.")
        return None


def enviar_album(pngs, legenda):
    """Várias imagens numa só mensagem do Telegram (álbum), com a legenda na primeira."""
    token, chat = os.environ.get("TELEGRAM_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        raise RuntimeError("TELEGRAM_TOKEN / TELEGRAM_CHAT_ID não definidos")
    media = [{"type": "photo", "media": f"attach://f{i}", **({"caption": legenda[:1000]} if i == 0 else {})} for i in range(len(pngs))]
    import json
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMediaGroup", data={"chat_id": chat, "media": json.dumps(media)},
                      files={f"f{i}": (f"1gv_{i}.png", png, "image/png") for i, png in enumerate(pngs)}, timeout=120)
    if not r.ok:
        raise RuntimeError(f"Telegram sendMediaGroup {r.status_code}: {r.text[:200]}")
    print("Imagens enviadas para o Telegram.")


def legenda_curta(r, a):
    nomes = " / ".join(e["titulares"][0]["nome"] if e["titulares"] else "sem dados" for e in a["equipas"]) if a else "sem marcadores"
    c = contas(r, a) if a else {"veredito": "", "ev": None}
    sinal = {"sim": "✅", "quase": "🟡", "nao": "❌"}.get(c["veredito"], "⚠️")
    ev = f" {c['ev']:+.2f} €".replace(".", ",") if c["ev"] is not None else ""
    return f"{sinal} {r.casa} vs {r.fora}: {nomes}{ev}"


def enviar_grupo(lote):
    """Um só alerta para os jogos da mesma hora. lote: lista de (r, k, res, dados, texto, tipo)."""
    if len(lote) == 1:
        r, _, _, dados, texto, _ = lote[0]
        return enviar(r, dados, texto)
    hora = lote[0][0].hora
    topo = f"⚽ 1GV · {len(lote)} jogos às {hora}"
    if any(d and d.get("aviso") for _, _, _, d, _, _ in lote) or any(not d for _, _, _, d, _, _ in lote):
        topo += "\n⚠️ Há jogos sem onze oficial: confirma à mão."
    legenda = topo + "\n" + "\n".join(legenda_curta(r, d) for r, _, _, d, _, _ in lote) + "\nValores por 100 €."
    pngs = imagens_grupo(lote)
    sem_imagem = [t for r, _, _, d, t, _ in lote if not d]          # jogos sem dados nenhuns: vão no texto
    if pngs:
        try:
            if len(pngs) == 1:
                enviar_foto(pngs[0], legenda)
            else:
                enviar_album(pngs, legenda)
            if sem_imagem:
                enviar_telegram("\n\n".join(sem_imagem))
            return
        except Exception as ex:
            print(f"AVISO: o Telegram não aceitou as imagens ({type(ex).__name__}); envio em texto.")
    enviar_telegram(f"{topo}\n\n" + "\n\n— — —\n\n".join(t for _, _, _, _, t, _ in lote))


def enviar(r, a, texto):
    png = imagem(r, a) if a else None
    if png:
        nomes = " / ".join(e["titulares"][0]["nome"] if e["titulares"] else "sem dados" for e in a["equipas"])
        try:
            topo = f"⚠️ {a['aviso']}\n" if a.get("aviso") else ""
            enviar_foto(png, f"{topo}⚽ {r.casa} vs {r.fora} · {r.hora}\n{nomes}\n{veredito(contas(r, a))}")
            return
        except Exception as ex:
            print(f"AVISO: o Telegram não aceitou a imagem ({type(ex).__name__}); envio em texto.")
    enviar_telegram(texto)


def mensagem_sem_onze(r, reg, motivo):
    m = ", ".join(f"{x.jogador} ({x.equipa})" for x in reg.itertuples()) or "nenhum registado"
    return f"⚠️ 1GV · {r.casa} vs {r.fora} · {r.hora}\n{motivo} Confirma o onze à mão.\nMarcadores registados: {m}"


def atualizar_registo(r, a):
    """Fica registado o marcador titular de cada equipa: acrescenta o que faltar e troca quem não joga."""
    if not a["lam"]:
        return
    R = mk.ler_registo().reindex(columns=mk.COLUNAS_REGISTO).fillna("")
    for e in a["equipas"]:
        if not e["titulares"]:
            continue
        p = e["titulares"][0]
        deste = (R.data_jogo == r.data_jogo) & (R.casa == r.casa) & (R.fora == r.fora) & (R.equipa == e["nome"])
        if deste.any() and not e["nao_titular"] and not e["regressos"]:
            continue
        R = R[~deste]
        nova = {"data_jogo": r.data_jogo, "hora": r.hora, "liga": r.liga, "casa": r.casa, "fora": r.fora, "evento_espn": a["evento"],
                "jogador": p["nome"], "id_jogador": p["id"], "equipa": e["nome"], "quota": round(p["quota"], 3),
                "golos_jogador": int(p["golos"]), "remates_baliza_jogador": int(p["remates_baliza"]),
                "lam_equipa": round(e["le"], 2), "lam_adversario": round(e["la"], 2), "p_primeiro": round(p["prob"], 4),
                "odd_justa": round(1 / p["prob"], 2), "odd_minima": round(mk.MARGEM_VALOR / p["prob"], 2),
                "registado_em": f"{datetime.now(FUSO):%Y-%m-%d}", "cumpre": "S" if p["quota"] >= mk.MIN_QUOTA else "N"}
        R = pd.concat([R, pd.DataFrame([nova]).astype(str)], ignore_index=True).reindex(columns=mk.COLUNAS_REGISTO).fillna("")
    R.to_csv(mk.FICHEIRO_REGISTO, index=False, encoding="utf-8")


def git(*args):
    return subprocess.run(["git", *args], cwd=mk.PASTA, capture_output=True, text=True)


def guardar_no_git():
    git("add", FICHEIRO_ENVIADOS, mk.FICHEIRO_REGISTO)
    git("commit", "-m", "1GV: onzes enviados")
    for _ in range(3):
        if git("pull", "--rebase").returncode:
            git("rebase", "--abort")
        r = git("push")
        if r.returncode == 0:
            return
        time.sleep(5)
    print(f"AVISO: não consegui guardar no repositório: {r.stderr[-300:]}")


def passagem(a, feitos):
    """Trata os jogos que já se podem avisar, juntando num só alerta os que começam à mesma hora. Devolve quantos ficam à espera."""
    agora = datetime.now(FUSO)
    enviados = ler_enviados()
    feitos |= set(map(tuple, enviados[CHAVE].values))
    espera = 0
    prontos, faltam_onze = {}, {}          # por hora de início: jogos prontos e quantos ainda não estão
    for r, inicio in jogos_de_hoje(agora):
        k, faltam = (r.data_jogo, r.casa, r.fora), (inicio - agora).total_seconds() / 60
        if not a.todos and (k in feitos or not 0 < faltam <= JANELA_MIN):
            continue
        if not a.todos and faltam > VIGIAR_MIN:
            espera += 1
            faltam_onze[inicio] = faltam_onze.get(inicio, 0) + 1
            continue
        R = mk.ler_registo()
        reg = R[(R.data_jogo == r.data_jogo) & (R.casa == r.casa) & (R.fora == r.fora)]
        res, tipo, texto, motivo = None, "", "", ""
        if competicao(r.liga) is None:
            if a.todos or faltam <= AVISO_NAO_SEGUIDO_MIN:
                tipo, motivo = "sem dados", "A ESPN não tem este jogo."
        else:
            res = analisar(r, reg)
            if res:
                tipo, texto = "onze", mensagem(r, res)
            elif a.todos or faltam <= AVISO_SEM_ONZE_MIN:
                tipo, motivo = "sem onze", "O onze ainda não apareceu na ESPN."
        if motivo:
            texto = mensagem_sem_onze(r, reg, motivo)
        dados = res or (previsto(r, reg, motivo) if motivo and len(reg) else None)     # sem marcadores registados, só texto
        if not texto:
            espera += 1
            faltam_onze[inicio] = faltam_onze.get(inicio, 0) + 1
            continue
        prontos.setdefault(inicio, []).append((r, k, res, dados, texto, tipo))

    for inicio, lote in sorted(prontos.items(), key=lambda x: x[0]):
        faltam = (inicio - agora).total_seconds() / 60
        if faltam_onze.get(inicio) and faltam > ESPERA_GRUPO_MIN and not a.todos:
            print(f"{inicio:%H:%M}: {len(lote)} jogo(s) pronto(s), à espera dos onzes de mais {faltam_onze[inicio]} para enviar tudo junto")
            espera += len(lote)
            continue
        for r, k, _, _, texto, _ in lote:
            print(texto + "\n")
            feitos.add(k)
        if a.sem_telegram:
            pngs = imagens_grupo(lote) if len(lote) > 1 else [p for p in [imagem(lote[0][0], lote[0][3]) if lote[0][3] else None] if p]
            for n, png in enumerate(pngs or [], 1):
                nome = f"onzes_{inicio:%H%M}_{n}.png"
                open(nome, "wb").write(png)
                print(f"Imagem guardada: {nome}\n")
            continue
        enviar_grupo(lote)
        for r, k, res, _, _, tipo in lote:
            if res:
                atualizar_registo(r, res)
            novo = pd.DataFrame([[*k, f"{agora:%Y-%m-%d %H:%M}", tipo]], columns=CHAVE + ["enviado_em", "tipo"])
            enviados = pd.concat([enviados, novo], ignore_index=True)
        enviados.to_csv(FICHEIRO_ENVIADOS, index=False, encoding="utf-8")
        if a.git:
            guardar_no_git()
    return espera


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--git", action="store_true")
    ap.add_argument("--sem-telegram", action="store_true")
    ap.add_argument("--todos", action="store_true")
    a = ap.parse_args()
    feitos = set()
    while True:
        espera = passagem(a, feitos)
        print(f"{datetime.now(FUSO):%H:%M} · jogos à espera do onze: {espera}", flush=True)
        if not espera or not a.git:
            return
        time.sleep(INTERVALO_S)
        git("pull", "--ff-only")          # apanha jogos acrescentados entretanto à lista


if __name__ == "__main__":
    main()

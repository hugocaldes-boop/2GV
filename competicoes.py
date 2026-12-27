"""Competições a eliminar e europeias seguidas nos alertas de 2GV: código -> (competição na ESPN, nome).
Não estão no football-data.co.uk: os jogos, as odds e os resultados (aos 90 minutos) vêm da ESPN.
A ESPN não tem a Taça da Turquia nem a Taça da Liga portuguesa."""
TACAS_EUROPA = {
    "CL": ("uefa.champions", "Champions League"), "CLQ": ("uefa.champions_qual", "Champions · qualificação"),
    "EL": ("uefa.europa", "Liga Europa"), "ELQ": ("uefa.europa_qual", "Liga Europa · qualificação"),
    "ECL": ("uefa.europa.conf", "Liga Conferência"), "ECLQ": ("uefa.europa.conf_qual", "Conferência · qualificação"),
    "FAC": ("eng.fa", "Taça de Inglaterra"), "EFL": ("eng.league_cup", "Taça da Liga inglesa"),
    "DFB": ("ger.dfb_pokal", "Taça da Alemanha"), "CDR": ("esp.copa_del_rey", "Taça do Rei"),
    "TDP": ("por.taca.portugal", "Taça de Portugal"), "CDF": ("fra.coupe_de_france", "Taça de França"),
    "CIT": ("ita.coppa_italia", "Taça de Itália"), "KNVB": ("ned.cup", "Taça da Holanda"),
}
SLUGS_TACAS = {c: s for c, (s, _) in TACAS_EUROPA.items()}

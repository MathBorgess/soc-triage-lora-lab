"""Identidades verificáveis dos artefatos privados do treino oficial v2 r01."""

import hashlib
import json

SHA_MANIFESTO = "ee389b4d5be2e145654657ca19fc99638468391149dbc8e9e3348bb0315407a8"
SHA_TREINO = "f8e0d26475c5229be0b5bc3449f2ac8085aea87a90924a35772412f92e1d58c8"
SHA_EPISODIOS = "d9c5768f82575aa04d2a1dfab0c0429cfaf7556b233c24e1ce31e613ca3c526a"


def ler_treino(treino, manifesto):
    arquivo_manifesto = manifesto.read_bytes()
    if hashlib.sha256(arquivo_manifesto).hexdigest() != SHA_MANIFESTO:
        raise ValueError("O manifesto diverge do dataset oficial r01.")
    meta = json.loads(arquivo_manifesto)
    if (meta["tipo"], meta["split_autorizado_para_ajuste"], meta["sha256"]["train.jsonl"]) != (
        "oficial",
        "train",
        SHA_TREINO,
    ):
        raise ValueError("O manifesto não autoriza este treino.")
    bruto = treino.read_bytes()
    if treino.name != "train.jsonl" or hashlib.sha256(bruto).hexdigest() != SHA_TREINO:
        raise ValueError("Informe exclusivamente o arquivo de treino oficial.")
    rows = [json.loads(l) for l in bruto.splitlines()]
    if len(rows) != meta["por_split"]["train"] or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Número de IDs de treino incompatível com o manifesto.")
    for r in rows:
        if r["split"] != "train" or r["simulacao"] is not False:
            raise ValueError("Apenas Trajetórias oficiais de treino.")
    return rows

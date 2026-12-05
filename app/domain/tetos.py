"""
Tetos de gasto por categoria.

Cada usuário tem uma lista de tetos guardada no MESMO documento do perfil
(coleção "perfis" do MongoDB), no campo "tetos". Cada teto pode ser:
  - percentual da renda mensal (ex.: comida = 15%), ou
  - valor fixo em reais (ex.: lazer = R$ 300).

O cálculo (calcular_tetos) é uma função pura, sem banco, para ser fácil de
testar. O acesso ao Mongo e ao Postgres fica nas funções de baixo.
"""
from datetime import datetime, timezone

import pytz

# Categorias de GASTO aceitas para teto (as mesmas do add_transaction, sem
# "salário", que é entrada, e sem "investimento", que não é gasto de consumo).
CATEGORIAS_TETO = [
    "comida", "besteira", "estudo", "férias", "transporte", "moradia",
    "saúde", "lazer", "contas", "presente", "compras", "outros",
]


def calcular_tetos(itens: list[dict], renda_mensal: float | None) -> list[dict]:
    """Valida os tetos pedidos e devolve cada um com percentual E valor.

    itens: [{"categoria": "comida", "percentual": 15}, {"categoria": "lazer", "valor": 300}]
    Levanta ValueError com uma mensagem clara quando algo está errado.
    """
    if not itens:
        raise ValueError("Nenhum teto informado.")

    resultado, vistas = [], set()
    for item in itens:
        categoria = (item.get("categoria") or "").strip().lower()
        if categoria not in CATEGORIAS_TETO:
            raise ValueError(
                f"Categoria '{categoria}' inválida. Use uma destas: {', '.join(CATEGORIAS_TETO)}."
            )
        if categoria in vistas:
            raise ValueError(f"Categoria '{categoria}' repetida.")
        vistas.add(categoria)

        percentual, valor = item.get("percentual"), item.get("valor")
        if percentual is None and valor is None:
            raise ValueError(f"Informe percentual ou valor para '{categoria}'.")

        if percentual is not None:
            percentual = float(percentual)
            if not 0 < percentual <= 100:
                raise ValueError(f"Percentual de '{categoria}' precisa estar entre 0 e 100.")
            if not renda_mensal:
                raise ValueError("Sem renda mensal não dá para converter percentual em valor. Pergunte a renda ao usuário.")
            valor = round(renda_mensal * percentual / 100, 2)
        else:
            valor = float(valor)
            if valor <= 0:
                raise ValueError(f"Valor de '{categoria}' precisa ser maior que zero.")
            percentual = round(valor / renda_mensal * 100, 1) if renda_mensal else None

        resultado.append({"categoria": categoria, "percentual": percentual, "valor": valor})

    if renda_mensal:
        soma = sum(t["valor"] for t in resultado)
        if soma > renda_mensal:
            raise ValueError(
                f"A soma dos tetos (R$ {soma:.2f}) passa da renda mensal (R$ {renda_mensal:.2f})."
            )
    return resultado


def situacao_tetos(tetos: list[dict], gastos_mes: dict[str, float]) -> list[dict]:
    """Junta teto e gasto do mês de cada categoria (função pura)."""
    situacao = []
    for t in tetos:
        gasto = round(float(gastos_mes.get(t["categoria"], 0)), 2)
        usado = round(gasto / t["valor"] * 100, 1) if t["valor"] else 0
        if usado >= 100:
            status = "estourado"
        elif usado >= 80:
            status = "alerta"
        else:
            status = "ok"
        situacao.append({
            "categoria": t["categoria"],
            "teto":      t["valor"],
            "gasto_mes": gasto,
            "restante":  round(t["valor"] - gasto, 2),
            "usado_pct": usado,
            "status":    status,
        })
    return situacao


# ------------------------------------------------------------------------------
# Banco (imports dentro das funções para o módulo poder ser testado sem banco)
# ------------------------------------------------------------------------------
def salvar_tetos(user_id: str, itens: list[dict], renda_mensal: float | None = None) -> list[dict]:
    from app.domain.perfil import col_perfis

    perfil = col_perfis.find_one({"user_id": user_id}, {"_id": 0}) or {}
    renda = renda_mensal or perfil.get("renda_mensal")
    tetos = calcular_tetos(itens, renda)

    campos = {"user_id": user_id, "tetos": tetos, "tetos_atualizados_em": datetime.now(timezone.utc)}
    if renda_mensal and not perfil.get("renda_mensal"):
        campos["renda_mensal"] = renda_mensal
    col_perfis.update_one({"user_id": user_id}, {"$set": campos}, upsert=True)
    return tetos


def buscar_tetos(user_id: str) -> tuple[list[dict], float | None]:
    from app.domain.perfil import col_perfis

    perfil = col_perfis.find_one({"user_id": user_id}, {"_id": 0}) or {}
    return perfil.get("tetos") or [], perfil.get("renda_mensal")


def gastos_do_mes_por_categoria() -> dict[str, float]:
    """Soma os GASTOS (type=2) do mês atual, no fuso de São Paulo, por categoria."""
    from app.tools.db import get_conn

    hoje = datetime.now(pytz.timezone("America/Sao_Paulo")).date()
    inicio = hoje.replace(day=1)
    conn = get_conn()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT LOWER(c.name), COALESCE(SUM(t.amount), 0)
            FROM transactions t
            JOIN categories c ON t.category_id = c.id
            WHERE t.type = 2
              AND (t.occurred_at AT TIME ZONE 'America/Sao_Paulo')::date BETWEEN %s AND %s
            GROUP BY LOWER(c.name);
            """,
            (inicio, hoje),
        )
        return {nome: float(total) for nome, total in cur.fetchall()}
    finally:
        cur.close()
        conn.close()

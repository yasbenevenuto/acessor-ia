from typing import Optional

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from pydantic import BaseModel, Field

from app.domain.tetos import (
    CATEGORIAS_TETO,
    buscar_tetos,
    gastos_do_mes_por_categoria,
    salvar_tetos,
    situacao_tetos,
)


def _user_id(config: RunnableConfig) -> Optional[str]:
    configuravel = (config or {}).get("configurable", {})
    return configuravel.get("user_id") or configuravel.get("thread_id")


class TetoItem(BaseModel):
    categoria: str = Field(..., description=f"Uma destas: {', '.join(CATEGORIAS_TETO)}.")
    percentual: Optional[float] = Field(None, description="Percentual da renda mensal (0 a 100).")
    valor: Optional[float] = Field(None, description="Valor fixo em reais, se o usuário preferir.")


@tool
def definir_tetos(tetos: list[TetoItem], config: RunnableConfig,
                  renda_mensal: Optional[float] = None) -> dict:
    """Grava os tetos de gasto mensais por categoria do usuário.

    Use SOMENTE depois que o usuário informou as categorias em que gasta e
    aprovou os tetos (ou passou os percentuais ele mesmo). Substitui os tetos
    anteriores por completo: envie SEMPRE a lista inteira.

    Args:
        tetos: lista com categoria e percentual OU valor de cada teto.
        renda_mensal: renda mensal em reais, se não houver perfil cadastrado.
    """
    user_id = _user_id(config)
    if not user_id:
        return {"status": "error", "message": "Não foi possível identificar o usuário."}
    itens = [t.model_dump() if isinstance(t, BaseModel) else dict(t) for t in tetos]
    try:
        salvos = salvar_tetos(user_id, itens, renda_mensal)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    return {"status": "ok", "tetos": salvos}


@tool
def consultar_tetos(config: RunnableConfig) -> dict:
    """Mostra os tetos de gasto do usuário e quanto já foi gasto no mês atual
    em cada categoria (teto, gasto_mes, restante, usado_pct, status).

    Chame: antes de aconselhar qualquer compra, depois de registrar um gasto,
    e sempre que o usuário falar de orçamento. Se voltar sem tetos, o usuário
    ainda não definiu: pergunte em quais categorias ele gasta.
    """
    user_id = _user_id(config)
    if not user_id:
        return {"status": "error", "message": "Não foi possível identificar o usuário."}
    tetos, renda = buscar_tetos(user_id)
    if not tetos:
        return {"status": "sem_tetos", "renda_mensal": renda,
                "message": "Usuário ainda não definiu tetos. Pergunte em quais categorias ele gasta."}
    try:
        gastos = gastos_do_mes_por_categoria()
    except Exception as exc:
        return {"status": "error", "message": f"Não consegui ler os gastos do mês: {exc}", "tetos": tetos}
    return {"status": "ok", "renda_mensal": renda, "situacao": situacao_tetos(tetos, gastos)}


TOOLS_TETOS = [definir_tetos, consultar_tetos]

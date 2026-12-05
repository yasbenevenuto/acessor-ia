import pytest

from app.domain.tetos import calcular_tetos, situacao_tetos


def test_percentual_vira_valor():
    tetos = calcular_tetos([{"categoria": "comida", "percentual": 15}], renda_mensal=4000)
    assert tetos == [{"categoria": "comida", "percentual": 15.0, "valor": 600.0}]


def test_valor_fixo_calcula_percentual():
    tetos = calcular_tetos([{"categoria": "Lazer", "valor": 400}], renda_mensal=4000)
    assert tetos[0]["categoria"] == "lazer"
    assert tetos[0]["percentual"] == 10.0


def test_percentual_sem_renda_da_erro():
    with pytest.raises(ValueError, match="renda"):
        calcular_tetos([{"categoria": "comida", "percentual": 10}], renda_mensal=None)


def test_categoria_invalida_da_erro():
    with pytest.raises(ValueError, match="inválida"):
        calcular_tetos([{"categoria": "salário", "percentual": 10}], renda_mensal=3000)


def test_soma_acima_da_renda_da_erro():
    with pytest.raises(ValueError, match="passa da renda"):
        calcular_tetos(
            [{"categoria": "moradia", "percentual": 70}, {"categoria": "lazer", "percentual": 40}],
            renda_mensal=3000,
        )


def test_situacao_marca_alerta_e_estouro():
    tetos = [
        {"categoria": "comida", "percentual": 15, "valor": 600},
        {"categoria": "lazer", "percentual": 5, "valor": 200},
        {"categoria": "transporte", "percentual": 5, "valor": 200},
    ]
    situacao = {s["categoria"]: s for s in situacao_tetos(tetos, {"comida": 500, "lazer": 250})}
    assert situacao["comida"]["status"] == "alerta"
    assert situacao["lazer"]["status"] == "estourado"
    assert situacao["lazer"]["restante"] == -50
    assert situacao["transporte"]["status"] == "ok"

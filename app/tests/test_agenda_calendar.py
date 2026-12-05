"""Testes da ponte com o Google Calendar que NÃO precisam de internet nem de login."""
import json

import pytest

from app.tools import calendar_mcp


def test_erro_de_login_vira_aviso_claro():
    texto = "MCP error -32600: No valid Google account tokens. Use the manage-accounts tool..."
    assert calendar_mcp._traduzir_erro_login(texto) == calendar_mcp.MENSAGEM_LOGIN
    assert calendar_mcp._traduzir_erro_login("ERRO da tool list-events: invalid_grant") == calendar_mcp.MENSAGEM_LOGIN


def test_resposta_normal_nao_e_alterada():
    texto = '{"events": []}'
    assert calendar_mcp._traduzir_erro_login(texto) == texto


def test_erro_do_asyncio_mostra_a_causa_real():
    grupo = BaseExceptionGroup("unhandled errors in a TaskGroup", [FileNotFoundError("npx sumiu")])
    assert calendar_mcp._explicar_erro(grupo) == "FileNotFoundError: npx sumiu"


def test_json_da_variavel_vira_arquivo(tmp_path):
    destino = calendar_mcp._gravar_json('{"installed": {"client_id": "abc"}}', tmp_path / "x.json", "VAR")
    assert json.loads(destino.read_text()) == {"installed": {"client_id": "abc"}}


def test_json_invalido_na_variavel_avisa(tmp_path):
    with pytest.raises(calendar_mcp.CalendarIndisponivel, match="VAR"):
        calendar_mcp._gravar_json("isso não é json", tmp_path / "x.json", "VAR")


def test_token_colado_na_variavel_e_gravado_so_uma_vez(tmp_path, monkeypatch):
    monkeypatch.setattr(calendar_mcp, "GOOGLE_CALENDAR_MCP_TOKEN_PATH", None)
    monkeypatch.setattr(calendar_mcp, "GOOGLE_CALENDAR_MCP_TOKEN_JSON", '{"normal": {"refresh_token": "r1"}}')
    monkeypatch.setattr(calendar_mcp, "PASTA_NUVEM", tmp_path)

    caminho = calendar_mcp._caminho_token()
    assert json.loads(open(caminho).read())["normal"]["refresh_token"] == "r1"

    # O MCP renovou o acesso e reescreveu o arquivo: o app NÃO pode sobrescrever de volta.
    open(caminho, "w").write('{"normal": {"refresh_token": "r2"}}')
    calendar_mcp._caminho_token()
    assert json.loads(open(caminho).read())["normal"]["refresh_token"] == "r2"


def test_agenda_recebe_data_de_brasilia():
    from unittest.mock import MagicMock, patch

    with patch("qdrant_client.QdrantClient", MagicMock()), patch("pymongo.MongoClient", MagicMock()):
        from app.graph import _agora_sao_paulo
    texto = _agora_sao_paulo().content
    assert "America/Sao_Paulo" in texto and "-0300" in texto
